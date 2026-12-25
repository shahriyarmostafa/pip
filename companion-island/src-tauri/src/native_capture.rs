//! Native Windows UI Automation + GDI capture server on 127.0.0.1:17421.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::thread;

#[derive(serde::Serialize)]
struct RectDto {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}

#[derive(serde::Serialize)]
struct WindowDto {
    hwnd: isize,
    title: String,
    process_name: String,
    rect: RectDto,
    is_elevated: bool,
}

#[derive(serde::Serialize)]
struct ElementDto {
    id: usize,
    role: String,
    name: String,
    rect: RectDto,
    state: String,
    value: String,
    is_password: bool,
}

#[derive(serde::Serialize)]
struct ObserveDto {
    ok: bool,
    window: WindowDto,
    elements: Vec<ElementDto>,
    capture_ms: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    image_bmp_b64: Option<String>,
}

pub fn start_server() {
    #[cfg(windows)]
    thread::spawn(|| {
        let listener = match TcpListener::bind("127.0.0.1:17421") {
            Ok(l) => l,
            Err(e) => {
                eprintln!("native_capture: failed to bind 127.0.0.1:17421: {e}");
                return;
            }
        };
        for stream in listener.incoming().flatten() {
            thread::spawn(move || handle_conn(stream));
        }
    });
}

#[cfg(windows)]
fn handle_conn(mut stream: TcpStream) {
    let _ = stream.set_read_timeout(Some(std::time::Duration::from_millis(500)));
    let _ = stream.set_write_timeout(Some(std::time::Duration::from_millis(1000)));
    let mut buf = [0u8; 2048];
    let n = match stream.read(&mut buf) {
        Ok(n) if n > 0 => n,
        _ => return,
    };
    let req = String::from_utf8_lossy(&buf[..n]);
    let first_line = req.lines().next().unwrap_or("");
    let path = first_line.split_whitespace().nth(1).unwrap_or("/");

    if path.starts_with("/health") {
        send_json(&mut stream, 200, r#"{"ok":true,"native":true}"#);
        return;
    }
    if path.starts_with("/observe") {
        let max_nodes = parse_query_usize(path, "max_nodes").unwrap_or(28).clamp(1, 200);
        let include_shot = parse_query_usize(path, "include_screenshot").unwrap_or(0) > 0;
        let result = win::observe(max_nodes, include_shot);
        match result {
            Ok(dto) => match serde_json::to_string(&dto) {
                Ok(body) => send_json(&mut stream, 200, &body),
                Err(_) => send_json(&mut stream, 500, r#"{"ok":false,"error":"serialize"}"#),
            },
            Err(msg) => {
                let body = serde_json::json!({"ok": false, "error": msg}).to_string();
                send_json(&mut stream, 500, &body);
            }
        }
        return;
    }
    send_json(&mut stream, 404, r#"{"ok":false,"error":"not found"}"#);
}

#[cfg(windows)]
fn parse_query_usize(path: &str, key: &str) -> Option<usize> {
    let q = path.split_once('?')?.1;
    for pair in q.split('&') {
        if let Some((k, v)) = pair.split_once('=') {
            if k == key {
                return v.parse::<usize>().ok();
            }
        }
    }
    None
}

#[cfg(windows)]
fn send_json(stream: &mut TcpStream, code: u16, body: &str) {
    let status = if code == 200 {
        "OK"
    } else if code == 404 {
        "Not Found"
    } else {
        "Internal Server Error"
    };
    let resp = format!(
        "HTTP/1.1 {code} {status}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\nAccess-Control-Allow-Origin: *\r\n\r\n{body}",
        body.len()
    );
    let _ = stream.write_all(resp.as_bytes());
    let _ = stream.flush();
}

#[cfg(windows)]
mod win {
    use super::{ElementDto, ObserveDto, RectDto, WindowDto};
    use base64::Engine;
    use std::ffi::OsString;
    use std::os::windows::ffi::OsStringExt;
    use std::path::Path;
    use std::time::Instant;
    use windows::Win32::Foundation::{BOOL, HWND, LPARAM, RECT};
    use windows::Win32::Graphics::Gdi::{
        BitBlt, CreateCompatibleBitmap, CreateCompatibleDC, DeleteDC, DeleteObject, GetDC,
        GetDIBits, ReleaseDC, SelectObject, BITMAPINFO, BITMAPINFOHEADER, BI_RGB, DIB_RGB_COLORS,
        SRCCOPY,
    };
    use windows::Win32::Security::{GetTokenInformation, TokenElevation, TOKEN_ELEVATION, TOKEN_QUERY};
    use windows::Win32::System::Com::{
        CoCreateInstance, CoInitializeEx, CoUninitialize, CLSCTX_INPROC_SERVER,
        COINIT_MULTITHREADED,
    };
    use windows::Win32::System::Threading::{
        OpenProcess, OpenProcessToken, QueryFullProcessImageNameW, PROCESS_NAME_WIN32,
        PROCESS_QUERY_LIMITED_INFORMATION,
    };
    use windows::Win32::UI::Accessibility::{
        CUIAutomation, IUIAutomation, IUIAutomationElement, TreeScope_Descendants,
        UIA_ButtonControlTypeId, UIA_CheckBoxControlTypeId, UIA_ComboBoxControlTypeId,
        UIA_EditControlTypeId, UIA_HyperlinkControlTypeId, UIA_ListItemControlTypeId,
        UIA_MenuItemControlTypeId, UIA_RadioButtonControlTypeId, UIA_SliderControlTypeId,
        UIA_TabItemControlTypeId,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        EnumWindows, GetForegroundWindow, GetWindowRect, GetWindowTextLengthW, GetWindowTextW,
        GetWindowThreadProcessId, IsIconic, IsWindowVisible,
    };

    fn is_overlay_window(title: &str, proc_name: &str) -> bool {
        let t = title.trim().to_lowercase();
        let p = proc_name.trim().to_lowercase();
        if p == "companion-island.exe" {
            return true;
        }
        matches!(
            t.as_str(),
            "companion" | "companion caption" | "program manager" | "windows input experience"
        ) || t.contains("open skydive")
    }

    fn window_title(hwnd: HWND) -> String {
        unsafe {
            let len = GetWindowTextLengthW(hwnd);
            if len <= 0 {
                return String::new();
            }
            let mut buf = vec![0u16; (len + 1) as usize];
            let got = GetWindowTextW(hwnd, &mut buf);
            if got <= 0 {
                return String::new();
            }
            OsString::from_wide(&buf[..got as usize])
                .to_string_lossy()
                .into_owned()
        }
    }

    fn process_info(hwnd: HWND) -> (String, bool) {
        unsafe {
            let mut pid = 0u32;
            GetWindowThreadProcessId(hwnd, Some(&mut pid));
            if pid == 0 {
                return (String::new(), false);
            }
            let Ok(handle) = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, false, pid) else {
                return (String::new(), false);
            };
            let mut buf = vec![0u16; 512];
            let mut sz = buf.len() as u32;
            let mut name = String::new();
            if QueryFullProcessImageNameW(
                handle,
                PROCESS_NAME_WIN32,
                windows::core::PWSTR(buf.as_mut_ptr()),
                &mut sz,
            )
            .is_ok()
                && sz > 0
            {
                let full = OsString::from_wide(&buf[..sz as usize])
                    .to_string_lossy()
                    .into_owned();
                name = Path::new(&full)
                    .file_name()
                    .map(|s| s.to_string_lossy().into_owned())
                    .unwrap_or(full);
            }
            let mut elevated = false;
            let mut token = windows::Win32::Foundation::HANDLE::default();
            if OpenProcessToken(handle, TOKEN_QUERY, &mut token).is_ok() {
                let mut elev = TOKEN_ELEVATION::default();
                let mut ret_len = 0u32;
                if GetTokenInformation(
                    token,
                    TokenElevation,
                    Some(&mut elev as *mut _ as *mut _),
                    std::mem::size_of::<TOKEN_ELEVATION>() as u32,
                    &mut ret_len,
                )
                .is_ok()
                {
                    elevated = elev.TokenIsElevated != 0;
                }
                let _ = windows::Win32::Foundation::CloseHandle(token);
            }
            let _ = windows::Win32::Foundation::CloseHandle(handle);
            (name, elevated)
        }
    }

    fn window_rect(hwnd: HWND) -> RectDto {
        unsafe {
            let mut r = RECT::default();
            let _ = GetWindowRect(hwnd, &mut r);
            RectDto {
                left: r.left,
                top: r.top,
                right: r.right,
                bottom: r.bottom,
            }
        }
    }

    unsafe extern "system" fn enum_cb(hwnd: HWND, lparam: LPARAM) -> BOOL {
        let out = &mut *(lparam.0 as *mut Option<HWND>);
        if !IsWindowVisible(hwnd).as_bool() || IsIconic(hwnd).as_bool() {
            return BOOL(1);
        }
        let title = window_title(hwnd);
        if title.trim().is_empty() {
            return BOOL(1);
        }
        let (proc_name, _) = process_info(hwnd);
        if is_overlay_window(&title, &proc_name) {
            return BOOL(1);
        }
        let r = window_rect(hwnd);
        if (r.right - r.left) < 120 || (r.bottom - r.top) < 80 {
            return BOOL(1);
        }
        *out = Some(hwnd);
        BOOL(0)
    }

    fn target_window() -> Option<WindowDto> {
        unsafe {
            let fg = GetForegroundWindow();
            let candidate = if !fg.is_invalid() {
                let title = window_title(fg);
                let (proc_name, _) = process_info(fg);
                if !title.trim().is_empty() && !is_overlay_window(&title, &proc_name) {
                    Some(fg)
                } else {
                    None
                }
            } else {
                None
            };
            let chosen = candidate.or_else(|| {
                let mut found: Option<HWND> = None;
                let _ = EnumWindows(Some(enum_cb), LPARAM(&mut found as *mut _ as isize));
                found
            })?;
            let title = window_title(chosen);
            let (process_name, is_elevated) = process_info(chosen);
            let rect = window_rect(chosen);
            Some(WindowDto {
                hwnd: chosen.0 as isize,
                title,
                process_name,
                rect,
                is_elevated,
            })
        }
    }

    fn role_name(ctrl_type_id: i32) -> Option<&'static str> {
        if ctrl_type_id == UIA_ButtonControlTypeId.0 {
            Some("button")
        } else if ctrl_type_id == UIA_EditControlTypeId.0 {
            Some("edit")
        } else if ctrl_type_id == UIA_HyperlinkControlTypeId.0 {
            Some("link")
        } else if ctrl_type_id == UIA_MenuItemControlTypeId.0 {
            Some("menu item")
        } else if ctrl_type_id == UIA_TabItemControlTypeId.0 {
            Some("tab item")
        } else if ctrl_type_id == UIA_ListItemControlTypeId.0 {
            Some("list item")
        } else if ctrl_type_id == UIA_CheckBoxControlTypeId.0 {
            Some("checkbox")
        } else if ctrl_type_id == UIA_RadioButtonControlTypeId.0 {
            Some("radio")
        } else if ctrl_type_id == UIA_ComboBoxControlTypeId.0 {
            Some("combobox")
        } else if ctrl_type_id == UIA_SliderControlTypeId.0 {
            Some("slider")
        } else {
            None
        }
    }

    fn extract_elements(hwnd: HWND, max_nodes: usize) -> Vec<ElementDto> {
        let mut out = Vec::new();
        unsafe {
            let hr = CoInitializeEx(None, COINIT_MULTITHREADED);
            let should_uninit = hr.is_ok();
            let auto_res: windows::core::Result<IUIAutomation> =
                CoCreateInstance(&CUIAutomation, None, CLSCTX_INPROC_SERVER);
            if let Ok(uia) = auto_res {
                if let (Ok(root), Ok(cond)) =
                    (uia.ElementFromHandle(hwnd), uia.CreateTrueCondition())
                {
                    if let Ok(arr) = root.FindAll(TreeScope_Descendants, &cond) {
                        let count = arr.Length().unwrap_or(0).clamp(0, 600);
                        for i in 0..count {
                            if out.len() >= max_nodes {
                                break;
                            }
                            let Ok(el): windows::core::Result<IUIAutomationElement> =
                                arr.GetElement(i)
                            else {
                                continue;
                            };
                            let Ok(ct) = el.CurrentControlType() else {
                                continue;
                            };
                            let Some(role) = role_name(ct.0) else {
                                continue;
                            };
                            let Ok(rect) = el.CurrentBoundingRectangle() else {
                                continue;
                            };
                            if (rect.right - rect.left) < 4 || (rect.bottom - rect.top) < 4 {
                                continue;
                            }
                            let name = el
                                .CurrentName()
                                .map(|b| b.to_string())
                                .unwrap_or_default()
                                .trim()
                                .to_string();
                            if name.is_empty() && role != "edit" {
                                continue;
                            }
                            let is_password = el
                                .CurrentIsPassword()
                                .map(|b| b.as_bool())
                                .unwrap_or(false);
                            out.push(ElementDto {
                                id: out.len() + 1,
                                role: role.to_string(),
                                name: name.chars().take(60).collect(),
                                rect: RectDto {
                                    left: rect.left,
                                    top: rect.top,
                                    right: rect.right,
                                    bottom: rect.bottom,
                                },
                                state: String::new(),
                                value: String::new(),
                                is_password,
                            });
                        }
                    }
                }
            }
            if should_uninit {
                CoUninitialize();
            }
        }
        out
    }

    fn capture_bmp_b64(rect: &RectDto) -> Option<String> {
        let w = rect.right - rect.left;
        let h = rect.bottom - rect.top;
        if w <= 0 || h <= 0 || w > 4096 || h > 4096 {
            return None;
        }
        unsafe {
            let screen_dc = GetDC(HWND::default());
            if screen_dc.is_invalid() {
                return None;
            }
            let mem_dc = CreateCompatibleDC(screen_dc);
            if mem_dc.is_invalid() {
                ReleaseDC(HWND::default(), screen_dc);
                return None;
            }
            let bmp = CreateCompatibleBitmap(screen_dc, w, h);
            if bmp.is_invalid() {
                let _ = DeleteDC(mem_dc);
                ReleaseDC(HWND::default(), screen_dc);
                return None;
            }
            let old = SelectObject(mem_dc, bmp);
            let ok = BitBlt(mem_dc, 0, 0, w, h, screen_dc, rect.left, rect.top, SRCCOPY).is_ok();
            let mut result = None;
            if ok {
                let row_bytes = ((w * 3 + 3) & !3) as usize;
                let data_len = row_bytes * (h as usize);
                let mut pixels = vec![0u8; data_len];
                let mut bi = BITMAPINFO::default();
                bi.bmiHeader.biSize = std::mem::size_of::<BITMAPINFOHEADER>() as u32;
                bi.bmiHeader.biWidth = w;
                bi.bmiHeader.biHeight = h;
                bi.bmiHeader.biPlanes = 1;
                bi.bmiHeader.biBitCount = 24;
                bi.bmiHeader.biCompression = BI_RGB.0;
                let lines = GetDIBits(
                    mem_dc,
                    bmp,
                    0,
                    h as u32,
                    Some(pixels.as_mut_ptr() as *mut _),
                    &mut bi,
                    DIB_RGB_COLORS,
                );
                if lines > 0 {
                    let file_size = 54 + data_len as u32;
                    let mut file_buf = Vec::with_capacity(file_size as usize);
                    file_buf.extend_from_slice(b"BM");
                    file_buf.extend_from_slice(&file_size.to_le_bytes());
                    file_buf.extend_from_slice(&0u32.to_le_bytes());
                    file_buf.extend_from_slice(&54u32.to_le_bytes());
                    file_buf.extend_from_slice(&40u32.to_le_bytes());
                    file_buf.extend_from_slice(&w.to_le_bytes());
                    file_buf.extend_from_slice(&h.to_le_bytes());
                    file_buf.extend_from_slice(&1u16.to_le_bytes());
                    file_buf.extend_from_slice(&24u16.to_le_bytes());
                    file_buf.extend_from_slice(&0u32.to_le_bytes());
                    file_buf.extend_from_slice(&(data_len as u32).to_le_bytes());
                    file_buf.extend_from_slice(&0u32.to_le_bytes());
                    file_buf.extend_from_slice(&0u32.to_le_bytes());
                    file_buf.extend_from_slice(&0u32.to_le_bytes());
                    file_buf.extend_from_slice(&0u32.to_le_bytes());
                    file_buf.extend_from_slice(&pixels);
                    result = Some(base64::engine::general_purpose::STANDARD.encode(file_buf));
                }
            }
            SelectObject(mem_dc, old);
            let _ = DeleteObject(bmp);
            let _ = DeleteDC(mem_dc);
            ReleaseDC(HWND::default(), screen_dc);
            result
        }
    }

    pub fn observe(max_nodes: usize, include_shot: bool) -> Result<ObserveDto, String> {
        let t0 = Instant::now();
        let window = target_window().ok_or_else(|| "no active desktop window".to_string())?;
        let hwnd = HWND(window.hwnd as *mut _);
        let elements = extract_elements(hwnd, max_nodes);
        let image_bmp_b64 = if include_shot {
            capture_bmp_b64(&window.rect)
        } else {
            None
        };
        let capture_ms = t0.elapsed().as_secs_f64() * 1000.0;
        Ok(ObserveDto {
            ok: true,
            window,
            elements,
            capture_ms: (capture_ms * 100.0).round() / 100.0,
            image_bmp_b64,
        })
    }
}
