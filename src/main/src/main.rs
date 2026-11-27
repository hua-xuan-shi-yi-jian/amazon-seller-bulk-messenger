#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod history;
mod store;
mod supervisor;
mod tray;
mod window_theme;

use tauri::Manager;

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            tray::show(app)
        }))
        .plugin(tauri_plugin_dialog::init())
        .setup(|app| {
            let root = if cfg!(debug_assertions) {
                store::project_dir().join(".local/dev")
            } else {
                app.path().app_data_dir()?
            };
            let state = supervisor::Desktop::open(root)?;
            state.apply_window_theme(app.handle());
            app.manage(state);
            tray::install(app.handle())?;
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            supervisor::list_tasks,
            supervisor::save_task,
            supervisor::save_preferences,
            supervisor::load_background_image,
            supervisor::save_background_image,
            supervisor::list_stores,
            supervisor::delete_task,
            supervisor::import_legacy,
            supervisor::list_runs,
            supervisor::list_followup_messages,
            supervisor::complete_followup,
            supervisor::list_order_outcomes,
            supervisor::export_order_history,
            supervisor::preview_order_history,
            supervisor::finish_order_history_import,
            supervisor::subscribe_run,
            supervisor::start_run,
            supervisor::control_run,
            supervisor::respond_to_prompt,
        ])
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
        })
        .run(tauri::generate_context!())
        .expect("desktop startup failed");
}
