use serde::{Deserialize, Serialize};
use std::path::Path;
use std::process::Command;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskbarStatus {
    pub visible: bool,
    pub x: i32,
    pub y: i32,
    pub width: i32,
    pub height: i32,
    pub is_light: bool,
    pub is_fullscreen: bool,
}

impl Default for TaskbarStatus {
    fn default() -> Self {
        Self {
            visible: false,
            x: 12,
            y: 0,
            width: 320,
            height: 44,
            is_light: false,
            is_fullscreen: false,
        }
    }
}

pub fn reveal_in_explorer(path: &Path) -> Result<(), String> {
    if !path.exists() {
        return Err("文件不存在".to_string());
    }
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        Command::new("explorer.exe")
            .arg(format!("/select,{}", path.to_string_lossy()))
            .creation_flags(CREATE_NO_WINDOW)
            .spawn()
            .map_err(|e| format!("打开资源管理器失败: {e}"))?;
        return Ok(());
    }
    #[cfg(not(windows))]
    {
        Ok(())
    }
}

#[cfg(windows)]
pub fn is_light_taskbar() -> bool {
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegOpenKeyExW, RegQueryValueExW, HKEY_CURRENT_USER, KEY_READ,
    };
    let subkey: Vec<u16> =
        "Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize\0"
            .encode_utf16()
            .collect();
    let val_name: Vec<u16> = "SystemUsesLightTheme\0".encode_utf16().collect();
    let mut hkey = std::ptr::null_mut();
    let rc = unsafe { RegOpenKeyExW(HKEY_CURRENT_USER, subkey.as_ptr(), 0, KEY_READ, &mut hkey) };
    if rc != 0 {
        return false;
    }
    let mut data: u32 = 0;
    let mut size: u32 = std::mem::size_of::<u32>() as u32;
    let qrc = unsafe {
        RegQueryValueExW(
            hkey,
            val_name.as_ptr(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            &mut data as *mut u32 as *mut u8,
            &mut size,
        )
    };
    unsafe { RegCloseKey(hkey) };
    qrc == 0 && data != 0
}

#[cfg(not(windows))]
pub fn is_light_taskbar() -> bool {
    false
}

#[cfg(windows)]
fn is_widgets_enabled() -> bool {
    use windows_sys::Win32::System::Registry::{
        RegCloseKey, RegOpenKeyExW, RegQueryValueExW, HKEY_CURRENT_USER, KEY_READ,
    };
    let subkey: Vec<u16> =
        "Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\Advanced\0"
            .encode_utf16()
            .collect();
    let val_name: Vec<u16> = "TaskbarDa\0".encode_utf16().collect();
    let mut hkey = std::ptr::null_mut();
    let rc = unsafe { RegOpenKeyExW(HKEY_CURRENT_USER, subkey.as_ptr(), 0, KEY_READ, &mut hkey) };
    if rc != 0 {
        return true;
    }
    let mut data: u32 = 1;
    let mut size: u32 = std::mem::size_of::<u32>() as u32;
    let qrc = unsafe {
        RegQueryValueExW(
            hkey,
            val_name.as_ptr(),
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            &mut data as *mut u32 as *mut u8,
            &mut size,
        )
    };
    unsafe { RegCloseKey(hkey) };
    if qrc != 0 {
        true
    } else {
        data != 0
    }
}

#[cfg(windows)]
pub fn compute_taskbar_status() -> TaskbarStatus {
    use windows_sys::Win32::Foundation::RECT;
    use windows_sys::Win32::Graphics::Gdi::{
        GetMonitorInfoW, MonitorFromWindow, MONITORINFO, MONITOR_DEFAULTTOPRIMARY,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        FindWindowW, GetForegroundWindow, GetWindowRect, IsWindowVisible,
    };

    let class_name: Vec<u16> = "Shell_TrayWnd\0".encode_utf16().collect();
    let hwnd = unsafe { FindWindowW(class_name.as_ptr(), std::ptr::null()) };
    if hwnd.is_null() {
        return TaskbarStatus::default();
    }
    let mut tb_rect = RECT {
        left: 0,
        top: 0,
        right: 0,
        bottom: 0,
    };
    if unsafe { GetWindowRect(hwnd, &mut tb_rect) } == 0 {
        return TaskbarStatus::default();
    }
    let tb_w = tb_rect.right - tb_rect.left;
    let tb_h = tb_rect.bottom - tb_rect.top;
    if tb_w <= 0 || tb_h <= 0 {
        return TaskbarStatus::default();
    }

    // 检查是否处于全屏状态
    let mut is_fullscreen = false;
    let fg = unsafe { GetForegroundWindow() };
    if !fg.is_null() && fg != hwnd && unsafe { IsWindowVisible(fg) } != 0 {
        let mut fg_rect = RECT {
            left: 0,
            top: 0,
            right: 0,
            bottom: 0,
        };
        if unsafe { GetWindowRect(fg, &mut fg_rect) } != 0 {
            let mon = unsafe { MonitorFromWindow(fg, MONITOR_DEFAULTTOPRIMARY) };
            if !mon.is_null() {
                let mut mi: MONITORINFO = unsafe { std::mem::zeroed() };
                mi.cbSize = std::mem::size_of::<MONITORINFO>() as u32;
                if unsafe { GetMonitorInfoW(mon, &mut mi) } != 0 {
                    let mr = mi.rcMonitor;
                    if fg_rect.left <= mr.left + 2
                        && fg_rect.top <= mr.top + 2
                        && fg_rect.right >= mr.right - 2
                        && fg_rect.bottom >= mr.bottom - 2
                    {
                        is_fullscreen = true;
                    }
                }
            }
        }
    }

    let widgets_offset = if is_widgets_enabled() { 184 } else { 14 };
    let height = (tb_h - 4).clamp(36, 44);
    let width = 320;
    let x = tb_rect.left + widgets_offset;
    let y = tb_rect.top + (tb_h - height) / 2;

    TaskbarStatus {
        visible: !is_fullscreen,
        x,
        y,
        width,
        height,
        is_light: is_light_taskbar(),
        is_fullscreen,
    }
}

#[cfg(not(windows))]
pub fn compute_taskbar_status() -> TaskbarStatus {
    TaskbarStatus::default()
}

/// 为任务栏悬浮窗设置 WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW，防止点击抢占前台焦点
#[cfg(windows)]
pub fn apply_taskbar_no_activate(hwnd_raw: isize) {
    use windows_sys::Win32::Foundation::HWND;
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetWindowLongW, SetWindowLongW, SetWindowPos, GWL_EXSTYLE, HWND_TOPMOST, SWP_NOACTIVATE,
        SWP_NOMOVE, SWP_NOSIZE, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
    };
    let hwnd = hwnd_raw as HWND;
    if hwnd.is_null() {
        return;
    }
    unsafe {
        let ex = GetWindowLongW(hwnd, GWL_EXSTYLE);
        SetWindowLongW(
            hwnd,
            GWL_EXSTYLE,
            ex | (WS_EX_NOACTIVATE as i32) | (WS_EX_TOOLWINDOW as i32),
        );
        SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        );
    }
}

#[cfg(windows)]
pub fn spawn_global_hotkey_listener<F>(on_hotkey: F) -> std::sync::mpsc::Sender<()>
where
    F: Fn(i32) + Send + 'static,
{
    use std::sync::mpsc;
    use windows_sys::Win32::UI::Input::KeyboardAndMouse::{
        RegisterHotKey, UnregisterHotKey, MOD_ALT, MOD_CONTROL, MOD_NOREPEAT, VK_BACK, VK_L,
        VK_LEFT, VK_RIGHT, VK_SPACE,
    };
    use windows_sys::Win32::UI::WindowsAndMessaging::{
        GetMessageW, PostThreadMessageW, MSG, WM_HOTKEY, WM_QUIT,
    };

    let (stop_tx, stop_rx) = mpsc::channel::<()>();
    let (tid_tx, tid_rx) = mpsc::channel::<u32>();

    std::thread::Builder::new()
        .name("GlobalHotkeyThread".to_string())
        .spawn(move || {
            let tid = unsafe { windows_sys::Win32::System::Threading::GetCurrentThreadId() };
            let _ = tid_tx.send(tid);

            let mods = MOD_CONTROL | MOD_ALT | MOD_NOREPEAT;
            let bindings = [
                (9001, VK_SPACE as u32),
                (9002, VK_RIGHT as u32),
                (9003, VK_LEFT as u32),
                (9004, VK_BACK as u32),
                (9005, VK_L as u32),
            ];
            let mut registered = Vec::new();
            for (hid, vk) in bindings {
                if unsafe { RegisterHotKey(std::ptr::null_mut(), hid, mods, vk) } != 0 {
                    registered.push(hid);
                }
            }

            let mut msg: MSG = unsafe { std::mem::zeroed() };
            while unsafe { GetMessageW(&mut msg, std::ptr::null_mut(), 0, 0) } > 0 {
                if msg.message == WM_HOTKEY {
                    on_hotkey(msg.wParam as i32);
                }
            }

            for hid in registered {
                unsafe { UnregisterHotKey(std::ptr::null_mut(), hid) };
            }
        })
        .ok();

    if let Ok(tid) = tid_rx.recv() {
        std::thread::Builder::new()
            .name("HotkeyStopWatcher".to_string())
            .spawn(move || {
                let _ = stop_rx.recv();
                unsafe { PostThreadMessageW(tid, WM_QUIT, 0, 0) };
            })
            .ok();
    }

    stop_tx
}
