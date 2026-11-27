use crate::store::Settings;
use tauri::AppHandle;

fn rgb(hex: &str) -> Option<[u32; 3]> {
    let digits = hex.strip_prefix('#')?;
    if digits.len() != 6 {
        return None;
    }
    let color = u32::from_str_radix(digits, 16).ok()?;
    Some([16, 8, 0].map(|shift| (color >> shift) & 0xff))
}

fn light_background([r, g, b]: [u32; 3]) -> bool {
    let linear = |channel: u32| {
        let value = f64::from(channel) / 255.0;
        if value <= 0.04045 {
            value / 12.92
        } else {
            ((value + 0.055) / 1.055).powf(2.4)
        }
    };
    linear(r) * 0.2126 + linear(g) * 0.7152 + linear(b) * 0.0722 > 0.35
}

#[cfg(windows)]
pub fn apply(app: &AppHandle, preferences: &Settings) {
    use serde_json::Value;
    use tauri::Manager;
    use windows_sys::Win32::Graphics::Dwm::{
        DwmSetWindowAttribute, DWMWA_BORDER_COLOR, DWMWA_CAPTION_COLOR, DWMWA_TEXT_COLOR,
        DWMWA_USE_IMMERSIVE_DARK_MODE,
    };

    let Some(hwnd) = app
        .get_webview_window("main")
        .and_then(|window| window.hwnd().ok())
    else {
        return;
    };
    let colors: Value =
        serde_json::from_str(include_str!("../../shared/theme-colors.json")).expect("theme palette");
    let theme = preferences.get("theme").and_then(Value::as_str).unwrap_or("blue");
    let accent = colors[theme]
        .as_str()
        .and_then(rgb)
        .unwrap_or([172, 215, 255]);
    let background = preferences.get("backgroundColor").and_then(Value::as_str)
        .and_then(rgb).unwrap_or([38, 39, 49]);
    let light = light_background(background);
    let (base, weight, text) = if light {
        ([243, 243, 246], 38, [32, 35, 44])
    } else {
        ([38, 39, 49], 33, [246, 246, 249])
    };
    let mix = |first: u32, second: u32, amount: u32| {
        (first * (100 - amount) + second * amount) / 100
    };
    let caption = [0, 1, 2].map(|index| {
        let canvas = mix(base[index], background[index], weight);
        mix(canvas, accent[index], 22)
    });
    let color_ref = |[r, g, b]: [u32; 3]| r | (g << 8) | (b << 16);
    let attributes: [(i32, u32); 4] = [
        (DWMWA_USE_IMMERSIVE_DARK_MODE, u32::from(!light)),
        (DWMWA_BORDER_COLOR, color_ref(accent)),
        (DWMWA_CAPTION_COLOR, color_ref(caption)),
        (DWMWA_TEXT_COLOR, color_ref(text)),
    ];
    for (attribute, value) in attributes {
        // Older Windows builds reject custom frame colors and keep the system defaults.
        unsafe {
            DwmSetWindowAttribute(
                hwnd.0,
                attribute as u32,
                (&value as *const u32).cast(),
                std::mem::size_of_val(&value) as u32,
            );
        }
    }
}

#[cfg(not(windows))]
pub fn apply(_: &AppHandle, _: &Settings) {}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn background_tone_matches_light_and_dark_window_palettes() {
        assert!(light_background(rgb("#eaeaea").unwrap()));
        assert!(light_background(rgb("#f4c793").unwrap()));
        assert!(!light_background(rgb("#262731").unwrap()));
        assert!(!light_background(rgb("#236260").unwrap()));
        assert!(rgb("#fff").is_none());
        assert!(rgb("#invalid").is_none());
    }
}
