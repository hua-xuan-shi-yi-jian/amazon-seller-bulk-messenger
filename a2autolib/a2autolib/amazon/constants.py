#!/usr/bin/env python3
"""
亚马逊站点常量
==============
域名映射、国家别名、语言参数、选择器常量等静态数据。
"""

# ------------------------------------------------------------------
# 亚马逊域名 → 中文国家名映射（用于账户选择页精确匹配）
# ------------------------------------------------------------------
DOMAIN_TO_COUNTRY = {
    "amazon.com":   "美国",
    "amazon.ca":    "加拿大",
    "amazon.com.mx": "墨西哥",
    "amazon.co.uk": "英国",
    "amazon.de":    "德国",
    "amazon.fr":    "法国",
    "amazon.it":    "意大利",
    "amazon.es":    "西班牙",
    "amazon.nl":    "荷兰",
    "amazon.se":    "瑞典",
    "amazon.pl":    "波兰",
    "amazon.com.be": "比利时",
    "amazon.ie":    "爱尔兰",
    "amazon.co.jp": "日本",
    "amazon.com.au": "澳大利亚",
    "amazon.in":    "印度",
    "amazon.sg":    "新加坡",
    "amazon.ae":    "阿联酋",
    "amazon.sa":    "沙特阿拉伯",
    "amazon.com.tr": "土耳其",
    "amazon.eg":    "埃及",
    "amazon.com.br": "巴西",
}

# ------------------------------------------------------------------
# 国家名称中文 → 英文/本地语言别名
# ------------------------------------------------------------------
COUNTRY_NAME_ALIASES = {
    "英国":      ["United Kingdom", "UK"],
    "德国":      ["Germany", "Deutschland"],
    "法国":      ["France"],
    "意大利":    ["Italy", "Italia"],
    "西班牙":    ["Spain", "España"],
    "荷兰":      ["Netherlands"],
    "瑞典":      ["Sweden", "Sverige"],
    "波兰":      ["Poland", "Polska"],
    "比利时":    ["Belgium", "België"],
    "爱尔兰":    ["Ireland"],
    "美国":      ["United States", "USA", "US"],
    "加拿大":    ["Canada"],
    "墨西哥":    ["Mexico", "México"],
    "巴西":      ["Brazil", "Brasil"],
    "日本":      ["Japan"],
    "澳大利亚":  ["Australia"],
    "印度":      ["India"],
    "新加坡":    ["Singapore"],
    "中国":      ["China"],
    "阿联酋":    ["United Arab Emirates", "UAE"],
    "沙特阿拉伯": ["Saudi Arabia"],
    "土耳其":    ["Turkey", "Türkiye"],
    "埃及":      ["Egypt"],
    "南非":      ["South Africa"],
}

# ------------------------------------------------------------------
# 站点语言参数（URL 强制语言，减少切换站点时的重定向）
# ------------------------------------------------------------------
MARKETPLACE_LANG = {
    "英国": "en_GB", "德国": "de_DE", "法国": "fr_FR",
    "意大利": "it_IT", "西班牙": "es_ES", "荷兰": "nl_NL",
    "瑞典": "sv_SE", "波兰": "pl_PL", "比利时": "nl_BE",
    "爱尔兰": "en_GB", "美国": "en_US", "加拿大": "en_CA",
    "墨西哥": "es_MX", "巴西": "pt_BR", "日本": "ja_JP",
    "澳大利亚": "en_AU", "印度": "en_IN", "新加坡": "en_SG",
    "中国": "zh_CN", "阿联酋": "ar_AE", "沙特阿拉伯": "ar_SA",
    "土耳其": "tr_TR", "埃及": "ar_EG", "南非": "en_ZA",
}

# ------------------------------------------------------------------
# 多语言登录按钮选择器
# ------------------------------------------------------------------
SIGNIN_SELECTORS = [
    "input#signInSubmit",
    "button[type='submit']",
    "#signInSubmit",
    "input[name='signInSubmit']",
    "input[type='submit']",
    "button:has-text('Sign In')",
    "button:has-text('Anmelden')",
    "button:has-text('Accedi')",
    "button:has-text('Iniciar sesión')",
    "button:has-text('Se connecter')",
    "button:has-text('Aanmelden')",
    "button:has-text('Zaloguj się')",
    "button:has-text('Logga in')",
    "button:has-text('Inloggen')",
    "input#continue",
    "button:has-text('Continue')",
    "button:has-text('Weiter')",
    "button:has-text('Continua')",
]

# ------------------------------------------------------------------
# OTP/MFA 确认按钮选择器
# ------------------------------------------------------------------
OTP_CONFIRM_SELECTORS = [
    "input#auth-signin-button",
    "button[type='submit']",
    "#auth-signin-button",
    "input#signInSubmit",
    "input#continue",
    "button:has-text('Sign In')",
    "button:has-text('Sign in')",
    "button:has-text('登录')",
    "button:has-text('Continue')",
    "button:has-text('Weiter')",
    "button:has-text('Continua')",
    "button:has-text('Submit')",
    "button:has-text('Verify')",
    "button:has-text('Verify OTP')",
    "button:has-text('Submit code')",
    "input[type='submit']",
    "input#auth-submit-otp-button",
    "[data-testid='auth-signin-button']",
    "form#auth-mfa-form button",
]

# ------------------------------------------------------------------
# 弹窗关闭选择器
# ------------------------------------------------------------------
POPUP_DISMISS_SELECTORS = [
    "button[data-testid='guided-tour-later-button']",
    "button.modal-close",
    "button.vibes-ngs-form__ask-me-later-link",
    "button[aria-label='Close']",
]

# ------------------------------------------------------------------
# 账户选择页面元素
# ------------------------------------------------------------------
ACCOUNT_SWITCHER_LABEL = "span.full-page-account-switcher-account-label"
ACCOUNT_SWITCHER_BUTTON = "button.full-page-account-switcher-account-details"
ACCOUNT_SWITCHER_CONFIRM = "kat-button[data-test='confirm-selection']"

# 当前市场检测选择器
CURRENT_MARKET_SELECTOR = ".dropdown-account-switcher-header-label-regional"
