use crate::supervisor::Desktop;
use tauri::{
    menu::{Menu, MenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Manager,
};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};

pub fn show(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

pub fn install(app: &AppHandle) -> tauri::Result<()> {
    let open = MenuItem::with_id(app, "open", "打开主窗口", true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", "退出", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &quit])?;
    let icon = tauri::image::Image::from_bytes(include_bytes!(
        "../../../assets/icons/amazon_mail_tool.ico"
    ))?;
    TrayIconBuilder::new()
        .icon(icon)
        .tooltip("亚马逊说明书发送")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_tray_icon_event(|icon, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show(icon.app_handle());
            }
        })
        .on_menu_event(|app, event| match event.id.as_ref() {
            "open" => show(app),
            "quit" => {
                if !app.state::<Desktop>().is_active() {
                    app.exit(0);
                    return;
                }
                show(app);
                let handle = app.clone();
                app.dialog()
                    .message("任务仍在运行。停止任务并退出？")
                    .title("退出亚马逊说明书发送")
                    .buttons(MessageDialogButtons::OkCancel)
                    .show(move |confirmed| {
                        if confirmed && handle.state::<Desktop>().exit_when_stopped() {
                            handle.exit(0);
                        }
                    });
            }
            _ => {}
        })
        .build(app)?;
    Ok(())
}
