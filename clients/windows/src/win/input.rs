//! Input. Background mode: window messages posted to the bound target only
//! (the window under the point, or the target's focused window), checked
//! against the target's pid and start time; the pointer never moves.
//! Drive mode: SendInput records tagged with EVENT_TAG in dwExtraInfo,
//! refused while the user holds a modifier (keys the agent holds aside), kept
//! on the target's window in Private mode; what the agent holds is tracked
//! and released (`keys::drive`, `Input::release_all`).

use std::time::Duration;

use freefall_client_core::backend::Input;
use freefall_client_core::plan::{Held, PlannedEvent};
use freefall_client_core::privacy::TargetBinding;
use freefall_client_core::protocol::Mode;
use windows::Win32::Foundation::{HWND, LPARAM, POINT, WPARAM};
use windows::Win32::Graphics::Gdi::ScreenToClient;
use windows::Win32::UI::Input::KeyboardAndMouse::{
    GetAsyncKeyState, GetKeyboardLayout, HKL, INPUT, INPUT_0, INPUT_KEYBOARD, INPUT_MOUSE, KEYBD_EVENT_FLAGS,
    KEYBDINPUT, MAPVK_VK_TO_VSC, MOUSE_EVENT_FLAGS, MOUSEINPUT, MapVirtualKeyW, SendInput, VIRTUAL_KEY, VkKeyScanExW,
};
use windows::Win32::UI::WindowsAndMessaging::{
    GUITHREADINFO, GetCursorPos, GetForegroundWindow, GetGUIThreadInfo, GetSystemMetrics, GetWindowThreadProcessId,
    PostMessageW, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN, SM_SWAPBUTTON, SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN,
    WindowFromPoint,
};

use super::{monitor, probe};
use crate::background::{self, Msg};
use crate::keys::{self, EXTRA_INFO, Record};
use crate::winlist;

/// Holds what the agent holds down in drive mode, so the modifier guard
/// skips it and `release_all` lets go of it.
#[derive(Default)]
pub struct WinInput {
    held: Held,
    // Full-screen background typing stays bound to the last successful click.
    clicked: Option<(TargetBinding, isize)>,
    /// The layout the keys in `held` went down with (public #1561).
    held_layout: keys::HeldLayout<HKL>,
    /// The button mapping for any presses still held in drive mode.
    swapped: bool,
}

fn err(what: &'static str) -> impl Fn(windows::core::Error) -> String {
    move |e| format!("input: {what}: {e}")
}

/// The window is the bound instance's (same pid, same start time).
fn owned_by(h: HWND, target: TargetBinding) -> bool {
    !h.0.is_null() && probe::pid_of(h) == target.pid && probe::start_time(target.pid) == Some(target.start_time)
}

/// The target's control that takes keys: the thread's focus window; when
/// that is null (the app is in the background, so Windows reports no
/// focus), the caret's window, then the thread's active window, then the
/// topmost window. Each candidate must belong to the target.
fn focus_window(target: TargetBinding) -> Result<HWND, String> {
    let windows = probe::windows();
    let top = winlist::paint_order(&windows, target)
        .last()
        .map(|(h, _)| probe::hwnd(*h))
        .ok_or("off_target_window")?;
    // A Store app's input thread is its CoreWindow's, not the frame host's.
    let top = probe::hwnd(probe::owner_of(top).1);
    // SAFETY: plain queries on a window of the target.
    unsafe {
        let thread = GetWindowThreadProcessId(top, None);
        let mut gui = GUITHREADINFO {
            cbSize: size_of::<GUITHREADINFO>() as u32,
            ..Default::default()
        };
        let candidates = if GetGUIThreadInfo(thread, &mut gui).is_ok() {
            [gui.hwndFocus, gui.hwndCaret, gui.hwndActive].map(|h| h.0 as isize)
        } else {
            [0; 3]
        };
        let h = probe::hwnd(winlist::first_window(&candidates, top.0 as isize));
        if !owned_by(h, target) {
            return Err("off_target_window".into());
        }
        Ok(h)
    }
}

fn post(h: HWND, msg: u32, wparam: usize, lparam: isize) -> Result<(), String> {
    // SAFETY: PostMessageW copies the values; the window was checked to be the target's.
    unsafe { PostMessageW(Some(h), msg, WPARAM(wparam), LPARAM(lparam)) }.map_err(err("post"))
}

pub(super) fn in_scope(h: HWND) -> bool {
    use windows::Win32::Graphics::Gdi::{MONITOR_DEFAULTTONULL, MonitorFromWindow};
    use windows::Win32::UI::WindowsAndMessaging::{GA_ROOT, GetAncestor, IsWindowVisible};
    // SAFETY: read-only window queries. A destroyed window fails closed.
    let root = unsafe { GetAncestor(h, GA_ROOT) };
    if root.0.is_null() || !unsafe { IsWindowVisible(h) }.as_bool() {
        return false;
    }
    let pid = probe::pid_of(root);
    if pid == std::process::id()
        || probe::image_path(pid).is_none_or(|path| path.to_ascii_lowercase().ends_with("\\stardivedesktop.exe"))
    {
        return false;
    }
    let Ok(spec) = std::env::var("STARDIVE_DISPLAY") else {
        return true;
    };
    // SAFETY: monitor lookup does not access the target's memory.
    let actual = unsafe { MonitorFromWindow(root, MONITOR_DEFAULTTONULL) };
    !actual.0.is_null() && spec.split(',').next().and_then(|s| s.parse::<isize>().ok()) == Some(actual.0 as isize)
}

// Keep the sender in physical pixels all the way to PostMessageW. Windows
// virtualizes mouse messages for legacy receivers. Pre-scaling the point
// as well moves it twice on a scaled display.
fn message_point(h: HWND, mut point: POINT, client: bool) -> Result<isize, String> {
    // SAFETY: hit-tested HWND and writable stack storage.
    if client && !unsafe { ScreenToClient(h, &mut point) }.as_bool() {
        return Err("off_target_window".into());
    }
    background::checked_point(point.x, point.y)
}

fn background(events: &[PlannedEvent], target: TargetBinding, clicked: Option<isize>) -> Result<&'static str, String> {
    // An optional, restrictive allow-list for local fixture runs. It cannot
    // authorize input, change a binding or relax the normal ownership checks.
    if let Some(allowed) = std::env::var_os("STARDIVE_BACKGROUND_LIMIT") {
        let id = format!("{}:{}", target.pid, target.start_time);
        if !allowed.to_string_lossy().split(',').any(|item| item == id) {
            return Err("off_target_window".into());
        }
    }
    let msgs = background::messages(events)?;
    let mut focus = clicked.map(probe::hwnd);
    if let Some(h) = focus
        && (!owned_by(h, target) || !in_scope(h))
    {
        return Err("off_target_window".into());
    }
    for m in msgs {
        match m {
            Msg::Mouse { msg, x, y, wparam } => {
                let screen = POINT {
                    x: x.floor() as i32,
                    y: y.floor() as i32,
                };
                // SAFETY: plain queries; the result is checked before use.
                let h = unsafe { WindowFromPoint(screen) };
                if !owned_by(h, target) || clicked.is_some_and(|id| h.0 as isize != id) {
                    return Err("off_target_window".into());
                }
                post(h, msg, wparam, message_point(h, screen, true)?)?;
            }
            Msg::Wheel { msg, x, y, delta } => {
                let screen = POINT {
                    x: x.floor() as i32,
                    y: y.floor() as i32,
                };
                // SAFETY: as above.
                let h = unsafe { WindowFromPoint(screen) };
                if !owned_by(h, target) || clicked.is_some_and(|id| h.0 as isize != id || !in_scope(h)) {
                    return Err("off_target_window".into());
                }
                post(
                    h,
                    msg,
                    ((delta as u16) as usize) << 16,
                    message_point(h, screen, false)?,
                )?;
            }
            Msg::Key { msg, vk } => {
                let h = match focus {
                    Some(h) => h,
                    None => *focus.insert(focus_window(target)?),
                };
                if !owned_by(h, target) || (clicked.is_some() && !in_scope(h)) {
                    return Err("off_target_window".into());
                }
                // SAFETY: a pure mapping call.
                let scan = unsafe { MapVirtualKeyW(vk as u32, MAPVK_VK_TO_VSC) };
                let extended = keys::EXTENDED_VKS.contains(&vk);
                post(h, msg, vk as usize, background::key_lparam(msg, scan, extended))?;
            }
            Msg::Char { unit } => {
                let h = match focus {
                    Some(h) => h,
                    None => *focus.insert(focus_window(target)?),
                };
                if !owned_by(h, target) || (clicked.is_some() && !in_scope(h)) {
                    return Err("off_target_window".into());
                }
                post(h, background::WM_CHAR, unit as usize, 1)?;
            }
            Msg::Sleep { ms } => std::thread::sleep(Duration::from_millis(ms)),
        }
    }
    Ok("pid-events")
}

fn input(r: &Record, swapped: bool) -> Option<INPUT> {
    Some(match *r {
        Record::Mouse { dx, dy, data, flags } => INPUT {
            r#type: INPUT_MOUSE,
            Anonymous: INPUT_0 {
                mi: MOUSEINPUT {
                    dx,
                    dy,
                    mouseData: data as u32,
                    dwFlags: MOUSE_EVENT_FLAGS(if swapped { keys::swap_buttons(flags) } else { flags }),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Key { vk, scan, flags } => INPUT {
            r#type: INPUT_KEYBOARD,
            Anonymous: INPUT_0 {
                ki: KEYBDINPUT {
                    wVk: VIRTUAL_KEY(vk),
                    wScan: scan,
                    dwFlags: KEYBD_EVENT_FLAGS(flags),
                    time: 0,
                    dwExtraInfo: EXTRA_INFO,
                },
            },
        },
        Record::Sleep { .. } => return None,
    })
}

/// One SendInput call; returns how many records Windows accepted.
fn send(records: &[Record], swapped: bool) -> usize {
    let inputs: Vec<INPUT> = records.iter().filter_map(|r| input(r, swapped)).collect();
    if inputs.is_empty() {
        return records.len();
    }
    // SAFETY: a slice of fully initialized INPUT records.
    unsafe { SendInput(&inputs, size_of::<INPUT>() as i32) as usize }
}

/// The virtual screen and the foreground thread's keyboard layout.
fn screen_and_layout() -> (keys::VirtualScreen, HKL) {
    // SAFETY: system metrics and the foreground thread's layout are plain reads.
    unsafe {
        let screen = [
            GetSystemMetrics(SM_XVIRTUALSCREEN),
            GetSystemMetrics(SM_YVIRTUALSCREEN),
            GetSystemMetrics(SM_CXVIRTUALSCREEN),
            GetSystemMetrics(SM_CYVIRTUALSCREEN),
        ];
        let thread = GetWindowThreadProcessId(GetForegroundWindow(), None);
        (screen, GetKeyboardLayout(thread))
    }
}

fn layout_fn(layout: HKL) -> impl Fn(char) -> Option<i16> {
    move |c| {
        let mut units = [0u16; 2];
        // SAFETY: VkKeyScanExW is a pure lookup in the layout.
        (c.encode_utf16(&mut units).len() == 1).then(|| unsafe { VkKeyScanExW(units[0], layout) })
    }
}

type Pixel = (i32, i32);

// Interior samples only. The original tagged batch still owns the exact
// endpoint, button transitions and double-click timing.
fn glide_path(from: Pixel, to: Pixel) -> Vec<Pixel> {
    let dx = to.0 as f64 - from.0 as f64;
    let dy = to.1 as f64 - from.1 as f64;
    let distance = dx.hypot(dy);
    if distance < 8.0 {
        return vec![];
    }
    let count = (13.0 + distance.sqrt() * 0.52).min(32.0).round() as usize;
    let mut points = Vec::with_capacity(count);
    for i in 1..count {
        let t = i as f64 / count as f64;
        let s = t * t * (3.0 - 2.0 * t);
        let p = (from.0 + (dx * s).round() as i32, from.1 + (dy * s).round() as i32);
        if p != from && p != to && points.last() != Some(&p) {
            points.push(p);
        }
    }
    points
}

fn play_glide(
    path: &[Pixel],
    mut allowed: impl FnMut(Pixel) -> bool,
    mut post: impl FnMut(Pixel) -> Result<(), String>,
) -> Result<(), String> {
    // Do not introduce hover events in unrelated windows. An obstructed
    // path before the first sample leaves the normal direct route intact.
    if !path.iter().copied().all(&mut allowed) {
        return Ok(());
    }
    for &p in path {
        if !allowed(p) {
            return Err("off_target_window".into());
        }
        post(p)?;
    }
    Ok(())
}

fn glide(events: &[PlannedEvent], target: Option<TargetBinding>) -> Result<(), String> {
    use windows::Win32::Graphics::Gdi::{MONITOR_DEFAULTTONULL, MonitorFromPoint};
    use windows::Win32::UI::WindowsAndMessaging::{GA_ROOT, GetAncestor};
    let [PlannedEvent::MouseMove { x, y }, rest @ ..] = events else {
        return Ok(());
    };
    if !rest
        .chunks(2)
        .all(|pair| matches!(pair, [PlannedEvent::MouseDown { .. }, PlannedEvent::MouseUp { .. }]))
        || std::env::var("STARDIVE_GLIDE").as_deref() != Ok("1")
    {
        return Ok(());
    }
    let epoch = monitor::motion_epoch().ok_or("input: stopped")?;
    let mut start = POINT::default();
    // SAFETY: read-only OS queries, with a stack buffer for GetCursorPos.
    let front = unsafe {
        GetCursorPos(&mut start).map_err(err("cursor"))?;
        GetForegroundWindow()
    };
    let from = (start.x, start.y);
    let to = (x.floor() as i32, y.floor() as i32);
    let path = glide_path(from, to);
    if path.is_empty() {
        return Ok(());
    }
    let screen = screen_and_layout().0;
    let dest = POINT { x: to.0, y: to.1 };
    // SAFETY: window/monitor handles are used solely for immediate comparisons.
    let (hit, display) = unsafe { (WindowFromPoint(dest), MonitorFromPoint(dest, MONITOR_DEFAULTTONULL)) };
    if hit.0.is_null() || display.0.is_null() || !target.map_or_else(|| in_scope(hit), |t| owned_by(hit, t)) {
        return Err("off_target_window".into());
    }
    let belongs = |h| target.map_or_else(|| probe::pid_of(h) == probe::pid_of(hit), |t| owned_by(h, t));
    let allowed = |(x, y): Pixel| {
        let p = POINT { x, y };
        // SAFETY: read-only hit testing. Only glide within the foreground root.
        unsafe {
            let h = WindowFromPoint(p);
            MonitorFromPoint(p, MONITOR_DEFAULTTONULL) == display
                && !front.0.is_null()
                && GetAncestor(h, GA_ROOT) == front
                && GetAncestor(hit, GA_ROOT) == front
                && belongs(h)
        }
    };
    let guard = || {
        // SAFETY: no writes, abort if user takes over or the target changes.
        if monitor::motion_epoch() != Some(epoch)
            || screen_and_layout().0 != screen
            || unsafe {
                GetForegroundWindow() != front
                    || WindowFromPoint(dest) != hit
                    || MonitorFromPoint(dest, MONITOR_DEFAULTTONULL) != display
            }
            || [1, 2, 4, 5, 6].iter().any(|&vk| unsafe { GetAsyncKeyState(vk) } < 0)
        {
            return Err("input: interrupted".to_string());
        }
        keys::modifier_guard(&|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0, &[])
    };
    if allowed(from) {
        let begin = std::time::Instant::now();
        let mut n = 0;
        play_glide(&path, allowed, |(x, y)| {
            guard()?;
            let event = PlannedEvent::MouseMove {
                x: x as f64 + 0.5,
                y: y as f64 + 0.5,
            };
            let records = keys::records(&[event], screen)?;
            if send(&records, false) != 1 {
                return Err("input: move failed".into());
            }
            n += 1;
            std::thread::sleep(Duration::from_millis(n * 16).saturating_sub(begin.elapsed()));
            Ok(())
        })?;
    }
    guard()?;
    if !target.map_or_else(|| in_scope(hit), |t| owned_by(hit, t)) {
        return Err("off_target_window".into());
    }
    Ok(())
}

impl WinInput {
    fn drive(&mut self, events: &[PlannedEvent], target: Option<TargetBinding>) -> Result<&'static str, String> {
        // SAFETY: GetAsyncKeyState only reads key state.
        keys::modifier_guard(
            &|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0,
            &keys::held_vks(&self.held),
        )?;
        if target.is_some() || std::env::var_os("STARDIVE_DISPLAY").is_some() {
            // Private mode: the pointer and the keys stay on the bound app,
            // as in background mode. Checked before anything is sent.
            let mut cursor = POINT::default();
            // SAFETY: plain reads; results are checked before use.
            let (cursor, front) = unsafe {
                let _ = GetCursorPos(&mut cursor);
                (cursor, GetForegroundWindow())
            };
            let on_target = |x: f64, y: f64| {
                // SAFETY: a plain query; the window is checked against the target.
                let h = unsafe {
                    WindowFromPoint(POINT {
                        x: x.floor() as i32,
                        y: y.floor() as i32,
                    })
                };
                target.map_or_else(|| in_scope(h), |t| owned_by(h, t))
            };
            keys::require_on_target(
                events,
                (cursor.x as f64, cursor.y as f64),
                &on_target,
                target.map_or_else(|| in_scope(front), |t| owned_by(front, t)),
            )?;
        }
        if self.held.is_empty() {
            glide(events, target)?;
        }
        let (screen, front_layout) = screen_and_layout();
        let layout = self.held_layout.for_batch(front_layout);
        // Checked again before each typed character after the first (#939
        // review): Esc, a takeover, a held modifier or another window in
        // front stops the line within one pause.
        let user_input = monitor::user_input_count;
        // SAFETY: GetAsyncKeyState only reads key state.
        let modifiers =
            |held: &Held| keys::modifier_guard(&|vk| unsafe { GetAsyncKeyState(vk as i32) } < 0, &keys::held_vks(held));
        // SAFETY: a plain read.
        let front = || unsafe { GetForegroundWindow() }.0 as isize;
        let on_target = |w: isize| target.is_none_or(|t| owned_by(HWND(w as *mut _), t));
        let mut watch = keys::TypingWatch::new(&user_input, &modifiers, &front, &on_target);
        // A partial send can need a second call to release the same button.
        self.swapped = keys::swap_for_batch(&self.held, events, self.swapped, || {
            // SAFETY: a plain system metric read.
            unsafe { GetSystemMetrics(SM_SWAPBUTTON) != 0 }
        });
        let driven = keys::drive(
            events,
            screen,
            &layout_fn(layout),
            &mut self.held,
            &mut |records| send(records, self.swapped),
            &mut |ms| std::thread::sleep(Duration::from_millis(ms)),
            &mut |ms, held| {
                std::thread::sleep(Duration::from_millis(ms));
                watch.check(held)
            },
        );
        self.held_layout.after_batch(&self.held, layout);
        driven?;
        Ok("hid-events")
    }
}

impl Input for WinInput {
    fn screen_background(&self) -> bool {
        true
    }

    fn name(&self) -> &'static str {
        "win32"
    }

    fn post(
        &mut self,
        events: &[PlannedEvent],
        mode: Mode,
        target: Option<TargetBinding>,
    ) -> Result<&'static str, String> {
        match mode {
            Mode::Background if target.is_some() => background(events, target.unwrap(), None),
            Mode::Background => {
                if std::env::var_os("STARDIVE_DISPLAY").is_none() {
                    return Err("no_target_app".into());
                }
                let previous = self.clicked.take();
                let msgs = background::messages(events)?;
                let first = msgs.iter().find(|m| !matches!(m, Msg::Sleep { .. }));
                let (binding, id) = match first {
                    Some(Msg::Mouse { x, y, .. } | Msg::Wheel { x, y, .. }) => {
                        // SAFETY: hit test only. background rechecks scope and owner before posting.
                        let h = unsafe {
                            WindowFromPoint(POINT {
                                x: x.floor() as i32,
                                y: y.floor() as i32,
                            })
                        };
                        if !in_scope(h) {
                            return Err("off_target_window".into());
                        }
                        let pid = probe::pid_of(h);
                        let start_time = probe::start_time(pid).ok_or("off_target_window")?;
                        (TargetBinding { pid, start_time }, h.0 as isize)
                    }
                    _ => previous.ok_or("off_target_window")?,
                };
                let result = background(events, binding, Some(id))?;
                if !matches!(first, Some(Msg::Wheel { .. })) {
                    self.clicked = Some((binding, id));
                }
                Ok(result)
            }
            Mode::Drive => self.drive(events, target),
            Mode::DryRun | Mode::Guide => Err("bad_command: nothing is posted in this mode".into()),
        }
    }

    fn held(&self) -> Vec<String> {
        self.held.names()
    }

    fn release_all(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::release_records)
    }

    fn let_go(&mut self) -> Result<Vec<String>, String> {
        self.release_with(keys::let_go_records)
    }
}

type Records = fn(&Held, keys::VirtualScreen, &dyn Fn(char) -> Option<i16>) -> Vec<keys::Record>;

impl WinInput {
    fn release_with(&mut self, records_for: Records) -> Result<Vec<String>, String> {
        if self.held.is_empty() {
            return Ok(Vec::new());
        }
        let names = self.held.names();
        let (screen, front_layout) = screen_and_layout();
        let layout = self.held_layout.for_release(front_layout);
        let records = records_for(&self.held, screen, &layout_fn(layout));
        // Forget them either way: retrying a blocked release would only repeat.
        self.held.clear();
        if send(&records, self.swapped) < records.len() {
            return Err(format!("input: Windows blocked releasing {}", names.join(", ")));
        }
        Ok(names)
    }
}

#[cfg(test)]
mod motion_tests {
    use super::*;

    #[test]
    fn glide_eases_without_overshoot_or_extra_clicks() {
        assert!(glide_path((0, 0), (4, 2)).is_empty());
        let path = glide_path((-1800, -90), (-100, 890));
        assert!((20..32).contains(&path.len()));
        assert!(path.windows(2).all(|w| w[0].0 < w[1].0 && w[0].1 < w[1].1));
        assert!(path[0].0 > -1800 && path.last().unwrap().0 < -100);
        let mid = path.len() / 2;
        assert!(path[1].0 - path[0].0 < path[mid].0 - path[mid - 1].0);
        let mut seen = vec![];
        play_glide(
            &path,
            |_| true,
            |p| {
                seen.push(p);
                Ok(())
            },
        )
        .unwrap();
        assert_eq!(seen, path);
    }

    #[test]
    fn glide_never_crosses_obstruction_or_continues_after_interruption() {
        let path = [(1, 1), (2, 2), (3, 3)];
        let mut seen = vec![];
        play_glide(
            &path,
            |p| p.0 != 2,
            |p| {
                seen.push(p);
                Ok(())
            },
        )
        .unwrap();
        assert!(seen.is_empty());
        let mut checks = 0;
        let result = play_glide(
            &path,
            |_| {
                checks += 1;
                checks < 5
            },
            |p| {
                seen.push(p);
                Ok(())
            },
        );
        assert!(result.is_err());
        assert_eq!(seen, [(1, 1)]);
        let result = play_glide(&path, |_| true, |_| Err("input: interrupted".to_string()));
        assert!(result.is_err());
    }
}
