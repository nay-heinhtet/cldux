//! Per-window state the app keeps locally:
//! `~/.local/state/cldux/windows.json`, keyed by projection id.

use serde::{Deserialize, Serialize};
use std::path::PathBuf;

/// Limits of the left sidebar's width, in pixels.
pub const SIDEBAR_MIN: f64 = 180.0;
pub const SIDEBAR_MAX: f64 = 500.0;

#[derive(Debug, Clone, Deserialize, Serialize, PartialEq)]
#[serde(default)]
pub struct WindowState {
    /// The `frontend_projection` subject key of this window.
    pub id: String,
    pub width: i32,
    pub height: i32,
    pub maximized: bool,
    /// The width the person dragged to. Stored as `sidebar_px` because the
    /// old `sidebar_width` held an upper limit, not the width on screen.
    #[serde(rename = "sidebar_px")]
    pub sidebar_width: f64,
    pub sidebar_visible: bool,
    pub selected: Option<String>,
    /// A blank window shows only its own workspaces; others are synced.
    pub blank: bool,
}

impl Default for WindowState {
    fn default() -> Self {
        Self {
            id: String::new(),
            width: 1280,
            height: 820,
            maximized: false,
            sidebar_width: 240.0,
            sidebar_visible: true,
            selected: None,
            blank: false,
        }
    }
}

#[derive(Debug, Clone, Default, Deserialize, Serialize, PartialEq)]
#[serde(default)]
pub struct WindowsFile {
    /// Keyed by session so test sessions never disturb the main layout.
    pub sessions: std::collections::BTreeMap<String, Vec<WindowState>>,
}

pub fn state_dir() -> PathBuf {
    std::env::var_os("XDG_STATE_HOME")
        .map(PathBuf::from)
        .unwrap_or_else(|| home().join(".local/state"))
        .join("cldux")
}

pub fn config_home() -> PathBuf {
    std::env::var_os("XDG_CONFIG_HOME").map(PathBuf::from).unwrap_or_else(|| home().join(".config"))
}

/// The server program: `CLDUX_SERVER_BIN`, else the one installed next to
/// this program, else `cmux-tui` on PATH.
pub fn server_bin() -> String {
    if let Ok(p) = std::env::var("CLDUX_SERVER_BIN") {
        return p;
    }
    let next = std::env::current_exe().ok().map(|p| p.with_file_name("cmux-tui")).filter(|p| p.is_file());
    next.map_or_else(|| "cmux-tui".into(), |p| p.to_string_lossy().into_owned())
}

pub fn home() -> PathBuf {
    std::env::var_os("HOME").map(PathBuf::from).unwrap_or_else(|| PathBuf::from("/"))
}

impl WindowsFile {
    pub fn path() -> PathBuf {
        state_dir().join("windows.json")
    }

    pub fn load_from(path: &std::path::Path) -> Self {
        std::fs::read_to_string(path).ok().and_then(|s| serde_json::from_str(&s).ok()).unwrap_or_default()
    }

    pub fn save_to(&self, path: &std::path::Path) -> std::io::Result<()> {
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir)?;
        }
        let tmp = path.with_extension("json.tmp");
        std::fs::write(&tmp, serde_json::to_vec_pretty(self).unwrap())?;
        std::fs::rename(tmp, path)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn round_trips_and_tolerates_missing_fields() {
        let dir = std::env::temp_dir().join(format!("cldux-state-{}", std::process::id()));
        let path = dir.join("windows.json");
        let mut f = WindowsFile::default();
        f.sessions.insert("test".into(), vec![WindowState { id: "w1".into(), width: 900, ..Default::default() }]);
        f.save_to(&path).unwrap();
        assert_eq!(WindowsFile::load_from(&path), f);
        std::fs::write(&path, r#"{"sessions":{"s":[{"id":"x"}]}}"#).unwrap();
        let g = WindowsFile::load_from(&path);
        assert_eq!(g.sessions["s"][0].width, 1280);
        assert!(!g.sessions["s"][0].blank);
        // The old field was an upper limit, so it is not read as the width.
        std::fs::write(&path, r#"{"sessions":{"s":[{"id":"x","sidebar_width":320.0}]}}"#).unwrap();
        assert_eq!(WindowsFile::load_from(&path).sessions["s"][0].sidebar_width, 240.0);
        std::fs::remove_dir_all(dir).unwrap();
    }
}
