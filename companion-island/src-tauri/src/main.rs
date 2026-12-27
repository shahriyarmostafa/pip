#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod native_capture;

use std::{io::Write, net::{SocketAddr, TcpStream}, sync::Mutex, thread, time::Duration};
use tauri::{
    menu::{Menu, MenuItem},
    tray::TrayIconBuilder,
    AppHandle, Emitter, Manager, PhysicalPosition, State, WebviewWindow,
};
use tauri_plugin_global_shortcut::{Code, GlobalShortcutExt, Modifiers, Shortcut, ShortcutState};

#[derive(Default)]
struct HitRects(Mutex<Vec<[f64; 4]>>);

#[derive(Clone, serde::Serialize)]
struct Point {
    x: f64,
    y: f64,
}

#[derive(Clone, Default, serde::Serialize)]
#[serde(rename_all = "camelCase")]
struct CaptionPayload {
    text: String,
    heard: String,
    streaming: bool,
    visible: bool,
    #[serde(default)]
    badge: String,
    #[serde(default)]
    badge_tone: String,
}

#[derive(Default)]
struct LatestCaption(Mutex<CaptionPayload>);

#[tauri::command]
fn set_hit_rects(rects: Vec<[f64; 4]>, state: State<HitRects>) {
    *state.0.lock().unwrap() = rects;
}

#[tauri::command]
fn get_caption(state: State<LatestCaption>) -> CaptionPayload {
    state.0.lock().unwrap().clone()
}

fn shutdown_sidecar() {
    let addr: SocketAddr = "127.0.0.1:17420".parse().unwrap();
    if let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(400)) {
        let _ = stream.set_write_timeout(Some(Duration::from_millis(400)));
        let _ = stream.write_all(
            b"POST /shutdown HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 0\r\nConnection: close\r\n\r\n",
        );
        let _ = stream.flush();
    }
}

/// Auto-launch bundled `pip-sidecar.exe` if port 17420 is not already serving.
fn ensure_sidecar_started(app: &AppHandle) {
    let addr: SocketAddr = "127.0.0.1:17420".parse().unwrap();
    if TcpStream::connect_timeout(&addr, Duration::from_millis(150)).is_ok() {
        return;
    }
    let mut candidates: Vec<std::path::PathBuf> = Vec::new();
    if let Ok(res_dir) = app.path().resource_dir() {
        candidates.push(res_dir.join("sidecar").join("pip-sidecar.exe"));
        candidates.push(res_dir.join("pip-sidecar.exe"));
    }
    if let Ok(exe_path) = std::env::current_exe() {
        if let Some(exe_dir) = exe_path.parent() {
            candidates.push(exe_dir.join("sidecar").join("pip-sidecar.exe"));
            candidates.push(exe_dir.join("pip-sidecar.exe"));
        }
    }
    let Some(sidecar) = candidates.into_iter().find(|p| p.is_file()) else { return };
    let mut cmd = std::process::Command::new(&sidecar);
    let data_dir = std::env::var_os("LOCALAPPDATA")
        .map(|d| std::path::PathBuf::from(d).join("Pip"));
    if let Some(ref dir) = data_dir {
        let _ = std::fs::create_dir_all(dir);
        if std::env::var_os("HF_HOME").is_none() {
            cmd.env("HF_HOME", dir.join("cache").join("hf"));
        }
        let log_path = dir.join("sidecar.log");
        if let Ok(log_out) = std::fs::OpenOptions::new().create(true).append(true).open(&log_path) {
            let log_err = log_out.try_clone().ok();
            cmd.stdout(std::process::Stdio::from(log_out));
            if let Some(err_f) = log_err {
                cmd.stderr(std::process::Stdio::from(err_f));
            } else {
                cmd.stderr(std::process::Stdio::null());
            }
        } else {
            cmd.stdout(std::process::Stdio::null())
                .stderr(std::process::Stdio::null());
        }
    } else {
        cmd.stdout(std::process::Stdio::null())
            .stderr(std::process::Stdio::null());
    }
    cmd.stdin(std::process::Stdio::null());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x08000000);
    }
    let _ = cmd.spawn();
}

#[tauri::command]
fn quit_app(app: AppHandle) {
    shutdown_sidecar();
    app.exit(0);
}

#[tauri::command]
fn set_caption(
    text: String,
    heard: String,
    streaming: bool,
    visible: bool,
    badge: Option<String>,
    badge_tone: Option<String>,
    app: AppHandle,
    state: State<LatestCaption>,
) {
    let payload = CaptionPayload {
        text,
        heard,
        streaming,
        visible,
        badge: badge.unwrap_or_default(),
        badge_tone: badge_tone.unwrap_or_default(),
    };
    *state.0.lock().unwrap() = payload.clone();
    let _ = app.emit_to("caption", "caption-state", payload);
    let Some(win) = app.get_webview_window("caption") else { return };
    if visible {
        let _ = win.set_ignore_cursor_events(true);
        let _ = win.show();
    } else {
        let _ = win.hide();
    }
}

/// Top center of the given monitor, in physical pixels so mixed DPI works.
fn place(win: &WebviewWindow, monitor: &tauri::Monitor) {
    let area = monitor.work_area();
    let width = (480.0 * monitor.scale_factor()) as i32;
    let x = area.position.x + (area.size.width as i32 - width) / 2;
    let _ = win.set_position(PhysicalPosition::new(x, area.position.y));
}

/// Right edge of the given monitor for pure transparent overlay captions.
fn place_caption(win: &WebviewWindow, monitor: &tauri::Monitor) {
    let area = monitor.work_area();
    let scale = monitor.scale_factor();
    let width = (380.0 * scale) as i32;
    let margin_r = (24.0 * scale) as i32;
    let margin_t = (76.0 * scale) as i32;
    let x = area.position.x + area.size.width as i32 - width - margin_r;
    let y = area.position.y + margin_t;
    let _ = win.set_position(PhysicalPosition::new(x, y));
}

fn next_monitor(app: &AppHandle, win: &WebviewWindow) {
    let (Ok(all), Ok(Some(current))) = (win.available_monitors(), win.current_monitor()) else { return };
    let i = all.iter().position(|m| m.position() == current.position()).unwrap_or(0);
    let target = &all[(i + 1) % all.len()];
    place(win, target);
    if let Some(cap) = app.get_webview_window("caption") {
        place_caption(&cap, target);
    }
}

/// Click-through: a window that ignores the mouse gets no mouse events, so the cursor is polled here.
fn watch_cursor(app: AppHandle) {
    thread::spawn(move || {
        let mut ignoring = false;
        let mut last = (f64::MIN, f64::MIN);
        let mut sleep_ms = 33u64;
        loop {
            thread::sleep(Duration::from_millis(sleep_ms));
            let Some(win) = app.get_webview_window("main") else { break };
            let (Ok(cursor), Ok(origin), Ok(scale)) = (app.cursor_position(), win.inner_position(), win.scale_factor()) else { continue };
            let x = (cursor.x - origin.x as f64) / scale;
            let y = (cursor.y - origin.y as f64) / scale;
            let inside = app.state::<HitRects>().0.lock().unwrap().iter()
                .any(|r| x >= r[0] && x <= r[0] + r[2] && y >= r[1] && y <= r[1] + r[3]);
            sleep_ms = if inside || y < 140.0 { 33 } else { 80 };
            if inside == ignoring {
                ignoring = !inside;
                let _ = win.set_ignore_cursor_events(ignoring);
            }
            if (x, y) != last {
                last = (x, y);
                let _ = win.emit("cursor", Point { x, y });
            }
        }
    });
}

fn main() {
    let toggle = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::Space);
    let talk = Shortcut::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::KeyM);

    tauri::Builder::default()
        .manage(HitRects::default())
        .manage(LatestCaption::default())
        .invoke_handler(tauri::generate_handler![set_hit_rects, set_caption, get_caption, quit_app])
        .on_window_event(|window, event| {
            if window.label() == "main" {
                if let tauri::WindowEvent::CloseRequested { .. } = event {
                    shutdown_sidecar();
                    window.app_handle().exit(0);
                }
            }
        })
        .plugin(
            tauri_plugin_global_shortcut::Builder::new()
                .with_handler(move |app, shortcut, event| {
                    if event.state() != ShortcutState::Pressed { return; }
                    if shortcut == &toggle {
                        if let Some(w) = app.get_webview_window("main") {
                            let _ = w.show();
                            let _ = w.set_focus();
                        }
                        let _ = app.emit("toggle", ());
                    } else if shortcut == &talk {
                        let _ = app.emit("talk", ());
                    }
                })
                .build(),
        )
        .setup(move |app| {
            // Another app may own a shortcut; that must not stop the companion from starting.
            for s in [toggle, talk] {
                if let Err(e) = app.global_shortcut().register(s) {
                    eprintln!("shortcut unavailable: {e}");
                }
            }
            #[cfg(target_os = "macos")]
            app.set_activation_policy(tauri::ActivationPolicy::Accessory);

            let item = |id: &str, label: &str| MenuItem::with_id(app, id, label, true, None::<&str>);
            let menu = Menu::with_items(app, &[
                &item("open", "Open conversation")?,
                &item("hands-free", "Toggle hands-free voice")?,
                &item("focus", "Toggle focus mode")?,
                &item("monitor", "Move to next display")?,
                &item("visible", "Show or hide")?,
                &item("quit", "Quit")?,
            ])?;
            TrayIconBuilder::new()
                .icon(app.default_window_icon().unwrap().clone())
                .menu(&menu)
                .on_menu_event(|app, event| {
                    let Some(win) = app.get_webview_window("main") else { return };
                    match event.id.as_ref() {
                        "open" => { let _ = win.show(); let _ = win.set_focus(); let _ = app.emit("toggle", ()); }
                        "hands-free" => { let _ = app.emit("hands-free", ()); }
                        "focus" => { let _ = app.emit("focus-mode", ()); }
                        "monitor" => next_monitor(app, &win),
                        "visible" => {
                            let _ = if win.is_visible().unwrap_or(true) { win.hide() } else { win.show() };
                        }
                        "quit" => { shutdown_sidecar(); app.exit(0); }
                        _ => {}
                    }
                })
                .build(app)?;

            let win = app.get_webview_window("main").unwrap();
            if let Ok(Some(monitor)) = win.primary_monitor() {
                place(&win, &monitor);
                if let Some(cap) = app.get_webview_window("caption") {
                    place_caption(&cap, &monitor);
                    let _ = cap.set_ignore_cursor_events(true);
                    let _ = cap.hide();
                }
            }
            watch_cursor(app.handle().clone());
            ensure_sidecar_started(app.handle());
            native_capture::start_server();
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("failed to start companion");
}
