//! Runs the carry-over from the old name (`cldux_core::carry`) at startup.

use crate::server::Server;
use adw::prelude::*;
use cldux_core::carry::{OLD_APP_ID, Roots};
use gtk::gio;

pub fn run(session: &str) -> Result<(), String> {
    let roots = Roots::from_env();
    if roots.done(session) {
        return Ok(());
    }
    let failed = |e: &dyn std::fmt::Display| format!("Your data from cmux-linux could not be copied: {e}\n\nNothing was lost. Start Cldux again to retry.");
    if roots.anything_old() {
        if old_app_running(session) {
            return Err("The old app (cmux-linux) is still running. Close it, then start Cldux again. Nothing was copied.".into());
        }
        roots.copy_files().map_err(|e| failed(&e))?;
        let server = Server::new(session);
        server.ensure_running().map_err(|e| failed(&e))?;
        roots.copy_records(session, |cmd, params| server.call(cmd, params)).map_err(|e| failed(&e))?;
        eprintln!("cldux: copied the data of cmux-linux");
    }
    roots.mark_done(session).map_err(|e| failed(&e))
}

fn old_app_running(session: &str) -> bool {
    let name = if session == "main" { OLD_APP_ID.to_string() } else { format!("{OLD_APP_ID}.s_{}", session.replace('-', "_")) };
    let Ok(bus) = gio::bus_get_sync(gio::BusType::Session, None::<&gio::Cancellable>) else { return false };
    let reply = bus.call_sync(
        Some("org.freedesktop.DBus"),
        "/org/freedesktop/DBus",
        "org.freedesktop.DBus",
        "NameHasOwner",
        Some(&(name,).to_variant()),
        None,
        gio::DBusCallFlags::NONE,
        5000,
        None::<&gio::Cancellable>,
    );
    reply.ok().and_then(|r| r.child_value(0).get::<bool>()).unwrap_or(false)
}

/// Says why the app cannot start, then ends it. It must not go on: saving
/// its own empty state would hide the data still to be copied.
pub fn stop(app: &adw::Application, why: &str) {
    eprintln!("cldux: {why}");
    let window = adw::ApplicationWindow::builder().application(app).title("Cldux").default_width(480).default_height(240).build();
    window.present();
    let dialog = adw::AlertDialog::new(Some("Cldux cannot start yet"), Some(why));
    dialog.add_response("quit", "Quit");
    dialog.set_close_response("quit");
    let app = app.downgrade();
    dialog.connect_response(None, move |_, _| {
        if let Some(app) = app.upgrade() {
            app.quit();
        }
    });
    dialog.present(Some(&window));
}
