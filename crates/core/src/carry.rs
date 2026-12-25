//! First start after the rename from cmux-linux: brings the user's data to
//! the new names. Files and server records are copied, never moved, and
//! nothing Cldux already has is overwritten. A marker is written only after
//! everything worked, so an interrupted copy runs again on the next start.

use crate::model::DOCK_WORKSPACE;
use crate::state::WindowsFile;
use crate::windows::{FRONTEND, SYNCED};
use serde_json::{Value, json};
use std::collections::BTreeSet;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};

pub const OLD_APP_ID: &str = "com.cmuxterm.CmuxLinux";
pub const OLD_FRONTEND: &str = "cmux-linux";
pub const OLD_DOCK: &str = "cmux-linux:dock";

/// Server records shared by all windows; each window has one more of its own.
const SHARED: &[&str] = &["canvas", "hibernated", "layout-templates", "ssh-workspaces", "workspace-meta"];

/// The XDG base folders.
pub struct Roots {
    pub config: PathBuf,
    pub state: PathBuf,
    pub data: PathBuf,
}

impl Roots {
    pub fn from_env() -> Self {
        let base = |var: &str, rest: &str| std::env::var_os(var).map(PathBuf::from).unwrap_or_else(|| crate::state::home().join(rest));
        Self {
            config: crate::state::config_home(),
            state: base("XDG_STATE_HOME", ".local/state"),
            data: base("XDG_DATA_HOME", ".local/share"),
        }
    }

    fn marker(&self, what: &str) -> PathBuf {
        self.state.join("cldux").join(format!("carried-{what}"))
    }

    /// Server records live per session, so each session is carried once.
    pub fn done(&self, session: &str) -> bool {
        self.marker(&format!("session-{session}")).exists()
    }

    pub fn mark_done(&self, session: &str) -> io::Result<()> {
        write_marker(&self.marker(&format!("session-{session}")))
    }

    /// Whether the old app ever ran here.
    pub fn anything_old(&self) -> bool {
        self.state.join(OLD_FRONTEND).exists() || self.data.join(OLD_FRONTEND).exists() || self.config.join("cmux/config.toml").exists()
    }

    /// Copies settings, local state, app data and the browser profile, once.
    /// `cmux.json` and the server's own files stay where they are.
    pub fn copy_files(&self) -> io::Result<()> {
        let marker = self.marker("files");
        if marker.exists() {
            return Ok(());
        }
        copy_entry(&self.config.join("cmux/config.toml"), &self.config.join("cldux/config.toml"))?;
        // Left behind: things written again at each run, and sign-in data.
        copy_entries(&self.state.join(OLD_FRONTEND), &self.state.join("cldux"), &["auth-state", "claude-teams"])?;
        copy_entries(&self.data.join(OLD_FRONTEND), &self.data.join("cldux"), &["account.json", "icons"])?;
        write_marker(&marker)
    }

    /// The subjects of the old window records, current and backed up.
    fn window_ids(&self, session: &str) -> BTreeSet<String> {
        let old = self.state.join(OLD_FRONTEND);
        let windows = WindowsFile::load_from(&old.join("windows.json")).sessions.remove(session).unwrap_or_default();
        let mut ids: BTreeSet<String> = windows.into_iter().map(|w| w.id).collect();
        for snap in fs::read_dir(old.join("backups").join(session)).into_iter().flatten().flatten() {
            let text = fs::read_to_string(snap.path().join("windows.json")).unwrap_or_default();
            let map: serde_json::Map<String, Value> = serde_json::from_str(&text).unwrap_or_default();
            ids.extend(map.keys().cloned());
        }
        ids.insert(SYNCED.into());
        ids
    }

    /// Copies the server's records to the new frontend key, leaving the old
    /// ones, and renames the hidden Dock workspace. `call` talks to the server.
    pub fn copy_records(&self, session: &str, call: impl Fn(&str, Value) -> Result<Value, String>) -> Result<(), String> {
        let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
        let ids = self.window_ids(session);
        let records = SHARED.iter().map(|s| ("shared", *s)).chain(ids.iter().map(|s| ("personal", s.as_str())));
        for (scope, subject) in records {
            let get = |frontend: &str| call("get-frontend-projection", json!({"frontend": frontend, "scope": scope, "subject_key": subject}));
            let present = |v: &Value| v.get("projection").is_some_and(|p| !p.is_null());
            if present(&get(FRONTEND)?) {
                continue;
            }
            let old = get(OLD_FRONTEND)?;
            if !present(&old) {
                continue;
            }
            let schema = old.get("schema_version").and_then(Value::as_u64).unwrap_or(1);
            call("put-frontend-projection", json!({"frontend": FRONTEND, "scope": scope, "subject_key": subject, "schema_version": schema,
                "projection": old["projection"], "origin": "cldux", "mutation_id": format!("carry-{stamp}-{subject}")}))?;
        }
        let tree = call("list-workspaces", json!({}))?;
        let named = |name: &str| tree["workspaces"].as_array().into_iter().flatten().find(|w| w["name"] == name);
        if named(DOCK_WORKSPACE).is_none()
            && let Some(dock) = named(OLD_DOCK)
        {
            call("rename-workspace", json!({"key": dock["key"], "name": DOCK_WORKSPACE, "origin": "cldux", "mutation_id": format!("carry-{stamp}-dock")}))?;
        }
        Ok(())
    }
}

fn write_marker(p: &Path) -> io::Result<()> {
    if let Some(dir) = p.parent() {
        fs::create_dir_all(dir)?;
    }
    fs::File::create(p)?.sync_all()
}

fn copy_entries(from: &Path, to: &Path, skip: &[&str]) -> io::Result<()> {
    let list = match fs::read_dir(from) {
        Ok(l) => l,
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(()),
        Err(e) => return Err(e),
    };
    for entry in list {
        let name = entry?.file_name();
        if !skip.iter().any(|s| name == *s) {
            copy_entry(&from.join(&name), &to.join(&name))?;
        }
    }
    Ok(())
}

/// Copies a file or folder to `to` unless something is there already. It
/// appears under its name only when whole.
fn copy_entry(from: &Path, to: &Path) -> io::Result<()> {
    if to.symlink_metadata().is_ok() || from.symlink_metadata().is_err() {
        return Ok(());
    }
    let (Some(dir), Some(name)) = (to.parent(), to.file_name()) else { return Ok(()) };
    fs::create_dir_all(dir)?;
    let part = dir.join(format!(".carry-{}", name.to_string_lossy()));
    if part.is_dir() {
        fs::remove_dir_all(&part)?;
    } else if part.symlink_metadata().is_ok() {
        fs::remove_file(&part)?;
    }
    copy_tree(from, &part).map_err(|e| io::Error::new(e.kind(), format!("{}: {e}", from.display())))?;
    if part.symlink_metadata().is_ok() {
        fs::rename(&part, to)?;
        fs::File::open(dir)?.sync_all()?;
    }
    Ok(())
}

/// Symlinks and sockets (Chromium's profile locks) are not data: skipped.
fn copy_tree(from: &Path, to: &Path) -> io::Result<()> {
    let meta = from.symlink_metadata()?;
    if meta.is_dir() {
        fs::create_dir(to)?;
        for entry in fs::read_dir(from)? {
            let name = entry?.file_name();
            copy_tree(&from.join(&name), &to.join(&name))?;
        }
        fs::File::open(to)?.sync_all()?;
        fs::set_permissions(to, meta.permissions())?;
    } else if meta.is_file() {
        fs::copy(from, to)?;
        fs::File::open(to)?.sync_all()?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::cell::RefCell;
    use std::collections::HashMap;

    fn roots(name: &str) -> (PathBuf, Roots) {
        let d = std::env::temp_dir().join(format!("cldux-carry-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        let r = Roots { config: d.join("config"), state: d.join("state"), data: d.join("data") };
        (d, r)
    }

    fn put(p: PathBuf, text: &str) {
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, text).unwrap();
    }

    fn read(p: PathBuf) -> String {
        fs::read_to_string(p).unwrap_or_default()
    }

    #[test]
    fn copies_files_once_without_overwriting() {
        let (d, r) = roots("files");
        assert!(!r.anything_old());
        put(r.config.join("cmux/config.toml"), "old settings");
        put(r.config.join("cmux/cmux.json"), "{}");
        put(r.config.join("cmux/client-id"), "server's");
        put(r.state.join("cmux-linux/windows.json"), "old windows");
        put(r.state.join("cmux-linux/trusted-commands.json"), "trusted");
        put(r.state.join("cldux/trusted-commands.json"), "mine");
        put(r.data.join("cmux-linux/cef-profile/Default/Cookies"), "cookie");
        put(r.data.join("cmux-linux/account.json"), "token");
        std::os::unix::fs::symlink("elsewhere", r.data.join("cmux-linux/cef-profile/SingletonLock")).unwrap();
        assert!(r.anything_old());
        r.copy_files().unwrap();
        assert_eq!(read(r.config.join("cldux/config.toml")), "old settings");
        assert!(!r.config.join("cldux/cmux.json").exists() && !r.config.join("cldux/client-id").exists());
        assert_eq!(read(r.state.join("cldux/windows.json")), "old windows");
        assert_eq!(read(r.state.join("cldux/trusted-commands.json")), "mine");
        assert_eq!(read(r.data.join("cldux/cef-profile/Default/Cookies")), "cookie");
        assert!(r.data.join("cldux/cef-profile/SingletonLock").symlink_metadata().is_err());
        assert!(!r.data.join("cldux/account.json").exists());
        assert_eq!(read(r.config.join("cmux/config.toml")), "old settings");
        put(r.state.join("cmux-linux/later"), "new in the old app");
        r.copy_files().unwrap();
        assert!(!r.state.join("cldux/later").exists());
        fs::remove_dir_all(d).unwrap();
    }

    #[test]
    fn an_interrupted_copy_runs_again() {
        use std::os::unix::fs::PermissionsExt;
        let (d, r) = roots("retry");
        let blocked = r.state.join("cmux-linux/scrollback/b");
        put(r.state.join("cmux-linux/scrollback/a"), "a");
        put(blocked.clone(), "b");
        fs::set_permissions(&blocked, fs::Permissions::from_mode(0)).unwrap();
        assert!(r.copy_files().is_err());
        assert!(!r.state.join("cldux/scrollback").exists());
        fs::set_permissions(&blocked, fs::Permissions::from_mode(0o600)).unwrap();
        r.copy_files().unwrap();
        assert_eq!(read(r.state.join("cldux/scrollback/b")), "b");
        fs::remove_dir_all(d).unwrap();
    }

    #[test]
    fn copies_server_records_and_renames_the_dock() {
        let (d, r) = roots("records");
        put(r.state.join("cmux-linux/windows.json"), r#"{"sessions":{"s":[{"id":"w1"}],"other":[{"id":"w9"}]}}"#);
        put(r.state.join("cmux-linux/backups/s/20260101-000000/windows.json"), r#"{"w2":{}}"#);
        let store = RefCell::new(HashMap::new());
        for k in ["cmux-linux shared canvas", "cmux-linux personal synced", "cmux-linux personal w1", "cmux-linux personal w2", "cmux-linux personal w9"] {
            store.borrow_mut().insert(k.to_string(), json!({"from": k}));
        }
        store.borrow_mut().insert("cldux personal w1".into(), json!("mine"));
        let renamed = RefCell::new(Vec::new());
        let call = |cmd: &str, p: Value| -> Result<Value, String> {
            let key = || format!("{} {} {}", p["frontend"].as_str().unwrap(), p["scope"].as_str().unwrap(), p["subject_key"].as_str().unwrap());
            Ok(match cmd {
                "get-frontend-projection" => json!({"projection": store.borrow().get(&key())}),
                "put-frontend-projection" => {
                    store.borrow_mut().insert(key(), p["projection"].clone());
                    json!({})
                }
                "list-workspaces" => json!({"workspaces": [{"key": "k", "name": OLD_DOCK}]}),
                _ => {
                    renamed.borrow_mut().push(p["name"].clone());
                    json!({})
                }
            })
        };
        r.copy_records("s", call).unwrap();
        let s = store.borrow();
        assert_eq!(s["cldux shared canvas"], json!({"from": "cmux-linux shared canvas"}));
        assert_eq!(s["cldux personal synced"], s["cmux-linux personal synced"]);
        assert_eq!(s["cldux personal w2"], s["cmux-linux personal w2"]);
        assert_eq!(s["cldux personal w1"], json!("mine"));
        assert!(!s.contains_key("cldux personal w9"));
        assert_eq!(*renamed.borrow(), vec![json!(DOCK_WORKSPACE)]);
        fs::remove_dir_all(d).unwrap();
    }
}
