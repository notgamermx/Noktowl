//! NoktOwl Windows Desktop App: system tray icon, global push-to-talk hotkey,
//! hidden bundled brain + UI server, and frameless app window launcher.
//!
//! Built with `#![windows_subsystem = "windows"]` so users never see a terminal.

#![cfg_attr(windows, windows_subsystem = "windows")]

#[cfg(not(windows))]
fn main() {
    eprintln!("noktowl-app is for Windows only.");
    std::process::exit(1);
}

#[cfg(windows)]
fn main() {
    win_app::run();
}

#[cfg(windows)]
mod win_app {
    use std::fs::{self, OpenOptions};
    use std::path::{Path, PathBuf};
    use std::process::{Child, Command, Stdio};
    use std::sync::Mutex;
    use std::thread;
    use std::time::Duration;

    use std::os::windows::process::CommandExt;
    use windows::Win32::Foundation::{HWND, LPARAM, LRESULT, POINT, WPARAM};
    use windows::Win32::System::LibraryLoader::GetModuleHandleW;
    use windows::Win32::UI::Input::KeyboardAndMouse::{
        HOT_KEY_MODIFIERS, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, MOD_SHIFT, RegisterHotKey, UnregisterHotKey,
    };
    use windows::Win32::UI::Shell::{
        NIF_ICON, NIF_MESSAGE, NIF_TIP, NIM_ADD, NIM_DELETE, NOTIFYICONDATAW, Shell_NotifyIconW, ShellExecuteW,
    };
    use windows::Win32::UI::WindowsAndMessaging::{
        AppendMenuW, CreatePopupMenu, CreateWindowExW, DefWindowProcW, DestroyMenu, DestroyWindow, DispatchMessageW,
        GetCursorPos, GetMessageW, HICON, IDI_APPLICATION, IMAGE_ICON, LR_DEFAULTSIZE, LR_LOADFROMFILE, LoadIconW,
        LoadImageW, MF_SEPARATOR, MF_STRING, MSG, PostQuitMessage, RegisterClassW, SW_SHOWNORMAL, SetForegroundWindow,
        TPM_BOTTOMALIGN, TPM_LEFTALIGN, TrackPopupMenu, TranslateMessage, WM_APP, WM_COMMAND, WM_DESTROY, WM_HOTKEY,
        WM_LBUTTONDBLCLK, WM_RBUTTONUP, WNDCLASSW,
    };
    use windows::core::{PCWSTR, w};

    const CREATE_NO_WINDOW: u32 = 0x0800_0000;
    const WM_TRAY: u32 = WM_APP + 1;
    const TRAY_ID: u32 = 1;
    const HOTKEY_PTT_ID: i32 = 1;

    const CMD_OPEN: usize = 1001;
    const CMD_LOGS: usize = 1002;
    const CMD_EXIT: usize = 1003;

    const UI_URL: &str = "http://127.0.0.1:8767";

    static CHILD: Mutex<Option<Child>> = Mutex::new(None);

    fn log_path() -> PathBuf {
        let base = std::env::var_os("LOCALAPPDATA")
            .map(PathBuf::from)
            .unwrap_or_else(|| PathBuf::from("."));
        let dir = base.join("NoktOwl").join("logs");
        let _ = fs::create_dir_all(&dir);
        dir.join("noktowl.log")
    }

    fn find_python(exe: &Path) -> Option<PathBuf> {
        let bin_dir = exe.parent()?;
        let root = bin_dir.parent().unwrap_or(bin_dir);
        // Bundled MSI / portable layout: <root>\brain\python\pythonw.exe or python.exe
        for rel in [
            "brain\\python\\pythonw.exe",
            "brain\\python\\python.exe",
            ".venv\\Scripts\\pythonw.exe",
            ".venv\\Scripts\\python.exe",
        ] {
            let p = root.join(rel);
            if p.is_file() {
                return Some(p);
            }
        }
        None
    }

    fn start_ui_server(exe: &Path) -> Option<Child> {
        let py = find_python(exe)?;
        let log = log_path();
        let out = OpenOptions::new().create(true).append(true).open(&log).ok();
        let err = OpenOptions::new().create(true).append(true).open(&log).ok();

        let mut cmd = Command::new(py);
        cmd.args(["-I", "-B", "-m", "noktowl.cli", "ui", "--port", "8767"])
            .creation_flags(CREATE_NO_WINDOW);
        if let Some(f) = out {
            cmd.stdout(Stdio::from(f));
        }
        if let Some(f) = err {
            cmd.stderr(Stdio::from(f));
        }
        cmd.spawn().ok()
    }

    fn open_app_window() {
        // Prefer Microsoft Edge in frameless --app mode (preinstalled on Windows 10/11).
        for edge in [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ] {
            if Path::new(edge).is_file() {
                let _ = Command::new(edge)
                    .arg(format!("--app={UI_URL}"))
                    .arg("--window-size=820,620")
                    .spawn();
                return;
            }
        }
        // Fallback: open in default browser
        let url_wide: Vec<u16> = UI_URL.encode_utf16().chain(std::iter::once(0)).collect();
        unsafe {
            ShellExecuteW(
                None,
                w!("open"),
                PCWSTR(url_wide.as_ptr()),
                PCWSTR::null(),
                PCWSTR::null(),
                SW_SHOWNORMAL,
            );
        }
    }

    fn open_log_file() {
        let p = log_path();
        let wide: Vec<u16> = p.to_string_lossy().encode_utf16().chain(std::iter::once(0)).collect();
        unsafe {
            ShellExecuteW(
                None,
                w!("open"),
                PCWSTR(wide.as_ptr()),
                PCWSTR::null(),
                PCWSTR::null(),
                SW_SHOWNORMAL,
            );
        }
    }

    fn load_owl_icon(exe: &Path) -> HICON {
        if let Some(bin_dir) = exe.parent() {
            let root = bin_dir.parent().unwrap_or(bin_dir);
            for candidate in [
                bin_dir.join("noktowl-icon.ico"),
                root.join("noktowl-icon.ico"),
                root.join("assets").join("noktowl-icon.ico"),
            ] {
                if candidate.is_file() {
                    let wide: Vec<u16> = candidate
                        .to_string_lossy()
                        .encode_utf16()
                        .chain(std::iter::once(0))
                        .collect();
                    if let Ok(h) = unsafe {
                        LoadImageW(
                            None,
                            PCWSTR(wide.as_ptr()),
                            IMAGE_ICON,
                            0,
                            0,
                            LR_LOADFROMFILE | LR_DEFAULTSIZE,
                        )
                    } {
                        return HICON(h.0);
                    }
                }
            }
        }
        unsafe { LoadIconW(None, IDI_APPLICATION).unwrap_or_default() }
    }

    fn parse_hotkey(spec: &str) -> (HOT_KEY_MODIFIERS, u32) {
        let mut mods = MOD_NOREPEAT;
        let mut vk: u32 = 0x20; // VK_SPACE
        for part in spec.split('+').map(|s| s.trim().to_ascii_lowercase()) {
            match part.as_str() {
                "ctrl" | "control" => mods |= MOD_CONTROL,
                "shift" => mods |= MOD_SHIFT,
                "alt" => mods |= MOD_ALT,
                "space" => vk = 0x20,
                "f8" => vk = 0x77,
                "f9" => vk = 0x78,
                "f10" => vk = 0x79,
                s if s.len() == 1 => {
                    let b = s.as_bytes()[0].to_ascii_uppercase();
                    if b.is_ascii_alphanumeric() {
                        vk = u32::from(b);
                    }
                }
                _ => {}
            }
        }
        (mods, vk)
    }

    fn read_configured_hotkey() -> String {
        if let Some(appdata) = std::env::var_os("APPDATA") {
            let cfg = PathBuf::from(appdata).join("NoktOwl").join("config.toml");
            if let Ok(text) = fs::read_to_string(cfg) {
                for line in text.lines() {
                    if let Some(rest) = line.trim().strip_prefix("ptt_hotkey") {
                        if let Some((_, val)) = rest.split_once('=') {
                            let clean = val.trim().trim_matches('"');
                            if !clean.is_empty() {
                                return clean.to_string();
                            }
                        }
                    }
                }
            }
        }
        "Ctrl+Shift+Space".to_string()
    }

    unsafe extern "system" fn wnd_proc(hwnd: HWND, msg: u32, wparam: WPARAM, lparam: LPARAM) -> LRESULT {
        match msg {
            WM_HOTKEY if wparam.0 as i32 == HOTKEY_PTT_ID => {
                open_app_window();
                LRESULT(0)
            }
            WM_TRAY => {
                let event = (lparam.0 & 0xFFFF) as u32;
                if event == WM_LBUTTONDBLCLK {
                    open_app_window();
                } else if event == WM_RBUTTONUP {
                    let mut pt = POINT::default();
                    let _ = unsafe { GetCursorPos(&mut pt) };
                    if let Ok(menu) = unsafe { CreatePopupMenu() } {
                        let _ = unsafe { AppendMenuW(menu, MF_STRING, CMD_OPEN, w!("Open NoktOwl")) };
                        let _ = unsafe { AppendMenuW(menu, MF_STRING, CMD_LOGS, w!("View Log File")) };
                        let _ = unsafe { AppendMenuW(menu, MF_SEPARATOR, 0, PCWSTR::null()) };
                        let _ = unsafe { AppendMenuW(menu, MF_STRING, CMD_EXIT, w!("Exit NoktOwl")) };
                        let _ = unsafe { SetForegroundWindow(hwnd) };
                        let _ = unsafe {
                            TrackPopupMenu(menu, TPM_BOTTOMALIGN | TPM_LEFTALIGN, pt.x, pt.y, Some(0), hwnd, None)
                        };
                        let _ = unsafe { DestroyMenu(menu) };
                    }
                }
                LRESULT(0)
            }
            WM_COMMAND => {
                match wparam.0 & 0xFFFF {
                    CMD_OPEN => open_app_window(),
                    CMD_LOGS => open_log_file(),
                    CMD_EXIT => {
                        let _ = unsafe { DestroyWindow(hwnd) };
                    }
                    _ => {}
                }
                LRESULT(0)
            }
            WM_DESTROY => {
                unsafe { PostQuitMessage(0) };
                LRESULT(0)
            }
            _ => unsafe { DefWindowProcW(hwnd, msg, wparam, lparam) },
        }
    }

    pub fn run() {
        let exe = std::env::current_exe().unwrap_or_default();
        if let Some(child) = start_ui_server(&exe) {
            if let Ok(mut guard) = CHILD.lock() {
                *guard = Some(child);
            }
        }

        let class_name = w!("NoktOwlTrayWindow");
        let hinstance = unsafe { GetModuleHandleW(None).unwrap_or_default() };
        let wc = WNDCLASSW {
            lpfnWndProc: Some(wnd_proc),
            hInstance: hinstance.into(),
            lpszClassName: class_name,
            ..Default::default()
        };
        unsafe { RegisterClassW(&wc) };

        let hwnd = match unsafe {
            CreateWindowExW(
                Default::default(),
                class_name,
                w!("NoktOwl"),
                Default::default(),
                0,
                0,
                0,
                0,
                None,
                None,
                Some(hinstance.into()),
                None,
            )
        } {
            Ok(h) => h,
            Err(_) => return,
        };

        // Add system tray icon
        let mut nid = NOTIFYICONDATAW {
            cbSize: std::mem::size_of::<NOTIFYICONDATAW>() as u32,
            hWnd: hwnd,
            uID: TRAY_ID,
            uFlags: NIF_MESSAGE | NIF_ICON | NIF_TIP,
            uCallbackMessage: WM_TRAY,
            hIcon: load_owl_icon(&exe),
            ..Default::default()
        };
        let tip: Vec<u16> = "NoktOwl Desktop Assistant (Esc twice to stop)"
            .encode_utf16()
            .take(127)
            .collect();
        nid.szTip[..tip.len()].copy_from_slice(&tip);
        let _ = unsafe { Shell_NotifyIconW(NIM_ADD, &nid) };

        // Register customizable push-to-talk hotkey
        let hotkey_str = read_configured_hotkey();
        let (mods, vk) = parse_hotkey(&hotkey_str);
        let _ = unsafe { RegisterHotKey(Some(hwnd), HOTKEY_PTT_ID, mods, vk) };

        // Wait until the local UI server is accepting connections (up to 15s), then open the window.
        thread::spawn(|| {
            for _ in 0..60 {
                if std::net::TcpStream::connect_timeout(&"127.0.0.1:8767".parse().unwrap(), Duration::from_millis(200))
                    .is_ok()
                {
                    break;
                }
                thread::sleep(Duration::from_millis(250));
            }
            open_app_window();
        });

        let mut msg = MSG::default();
        unsafe {
            while GetMessageW(&mut msg, None, 0, 0).as_bool() {
                let _ = TranslateMessage(&msg);
                DispatchMessageW(&msg);
            }
            let _ = UnregisterHotKey(Some(hwnd), HOTKEY_PTT_ID);
            let _ = Shell_NotifyIconW(NIM_DELETE, &nid);
        }

        if let Ok(mut guard) = CHILD.lock() {
            if let Some(mut c) = guard.take() {
                let _ = c.kill();
                let _ = c.wait();
            }
        }
    }
}
