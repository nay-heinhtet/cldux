//! Whether Chromium's sandbox can start here. Chromium aborts the whole
//! process, terminals window included, when it has no usable sandbox, so
//! this is checked before CEF starts.

use std::sync::OnceLock;

/// Shown in the browser pane, and logged once, when there is no sandbox.
pub const MISSING: &str = "The browser is off: this system does not let Chromium start its sandbox. Allow unprivileged user namespaces (sysctl kernel.unprivileged_userns_clone=1), then restart Cldux.";

/// Chromium's sandbox needs user namespaces here: no setuid helper
/// (`chrome-sandbox`) is shipped. Checked once per run.
pub fn available() -> bool {
    static AVAILABLE: OnceLock<bool> = OnceLock::new();
    *AVAILABLE.get_or_init(|| {
        let ok = user_namespaces();
        if !ok {
            eprintln!("cldux: {MISSING}");
        }
        ok
    })
}

/// Tries to create the namespaces in a child process. The second `unshare`
/// catches systems that allow a user namespace but strip its rights.
fn user_namespaces() -> bool {
    // The child only makes async-signal-safe calls, as fork requires in a
    // program with several threads.
    unsafe {
        let pid = libc::fork();
        if pid == 0 {
            let ok = libc::unshare(libc::CLONE_NEWUSER) == 0 && libc::unshare(libc::CLONE_NEWPID | libc::CLONE_NEWNET) == 0;
            libc::_exit(if ok { 0 } else { 1 });
        }
        if pid < 0 {
            return false;
        }
        let mut status = 0;
        while libc::waitpid(pid, &mut status, 0) < 0 {
            if std::io::Error::last_os_error().raw_os_error() != Some(libc::EINTR) {
                return false;
            }
        }
        libc::WIFEXITED(status) && libc::WEXITSTATUS(status) == 0
    }
}
