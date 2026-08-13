#!/usr/bin/env python3
"""
登录处理器
==========
处理亚马逊卖家后台登录流程（含两步验证和 OTP/MFA）。

核心原理（紫鸟 SKILL）:
    - 紫鸟插件自动填入账号密码和 OTP 验证码
    - 脚本只需点击「登录」按钮 → 等待 OTP 填入 → 点击确认
"""

import time
from playwright.sync_api import Page

from .delays import human_delay, page_loaded_delay
from .constants import SIGNIN_SELECTORS, OTP_CONFIRM_SELECTORS


class LoginHandler:
    """
    处理亚马逊卖家后台登录流程。

    用法:
        handler = LoginHandler(page)
        if handler.handle():
            print("登录成功")
    """

    def __init__(self, page: Page):
        self.page = page

    def handle(self, timeout: int = 120) -> bool:
        """
        三步登录流程：导航 → 登录按钮 → OTP 确认。

        返回 True 表示登录成功（在卖家后台），False 表示失败。
        """
        print("[login] 开始处理登录...")

        # Step 0: 确保在卖家后台域
        current_url = self.page.url.lower()
        if "sellercentral" not in current_url:
            print("[login] 导航到卖家后台...")
            try:
                self.page.goto(
                    "https://sellercentral.amazon.com/",
                    timeout=60000, wait_until="domcontentloaded",
                )
                page_loaded_delay()
            except Exception as e:
                print(f"[login] 导航失败: {e}")

        # Step 1: 已在卖家后台 → 直接返回
        current_url = self.page.url.lower()
        if ("sellercentral" in current_url and "signin" not in current_url
                and "mfa" not in current_url and "account-switcher" not in current_url):
            print("[login] 已在卖家后台，无需登录")
            return True

        # Step 2: 登录页 → 点击按钮（最多3轮）
        max_login_rounds = 3
        for login_round in range(max_login_rounds):
            current_url = self.page.url.lower()
            if "signin" not in current_url and "ap/signin" not in current_url:
                break

            if login_round == 0:
                print("[login] 检测到登录页面...")
            else:
                print(f"[login] 仍在登录页，第 {login_round+1} 轮尝试...")

            self._wait_password_filled()
            clicked = self._click_signin_button()

            if not clicked:
                print("  [login] 未找到按钮，尝试密码框按 Enter...")
                try:
                    pw_el = self.page.locator("input[type='password']").first
                    if pw_el.count() > 0:
                        pw_el.press("Enter", timeout=5000)
                        print("  [login] 已按 Enter")
                        human_delay(3.0, 5.0)
                except Exception:
                    pass

        # Step 3: OTP 验证码处理
        return self._handle_otp()

    def _wait_password_filled(self):
        """等待紫鸟填入密码。"""
        try:
            pw_el = self.page.locator("input[type='password']").first
            if pw_el.count() > 0:
                for _ in range(10):
                    try:
                        pw_val = pw_el.input_value() or ""
                        if len(pw_val) >= 4:
                            print(f"  [login] 密码已填入 ({len(pw_val)} 位)")
                            break
                    except Exception:
                        pass
                    time.sleep(1)
        except Exception:
            pass

    def _click_signin_button(self) -> bool:
        """遍历登录按钮选择器，点击第一个可见的。"""
        for sel in SIGNIN_SELECTORS:
            try:
                btn = self.page.locator(sel).first
                if btn.count() > 0 and btn.is_visible():
                    print(f"  [login] 点击: {sel}")
                    try:
                        btn.click(timeout=5000)
                    except Exception:
                        pass
                    time.sleep(3)
                    try:
                        self.page.wait_for_load_state("domcontentloaded", timeout=15000)
                    except Exception:
                        pass
                    human_delay(1.0, 2.0)
                    return True
            except Exception:
                continue
        return False

    def _handle_otp(self) -> bool:
        """处理 OTP/MFA 验证码确认。"""
        otp_handled = False
        _otp_stuck_rounds = 0

        for otp_sel in ["#auth-mfa-otpcode", "input[name='otpCode']", "input[name='code']"]:
            try:
                otp = self.page.locator(otp_sel).first
                if otp.count() > 0:
                    print("[login] 检测到 OTP 页面，等待紫鸟填入验证码...")
                    for _ in range(30):
                        try:
                            val = otp.input_value()
                            if val and len(val) >= 4:
                                if _otp_stuck_rounds == 0:
                                    print(f"  [login] OTP 已填入 ({len(val)} 位)")
                                human_delay(1.0, 2.0)

                                # 尝试点击确认按钮
                                for btn_sel in OTP_CONFIRM_SELECTORS:
                                    try:
                                        btn = self.page.locator(btn_sel).first
                                        if btn.count() > 0 and btn.is_visible(timeout=2000):
                                            btn.click(timeout=3000)
                                            print(f"  [login] 点击确认: {btn_sel}")
                                            otp_handled = True
                                            break
                                    except Exception:
                                        continue

                                # 降级：OTP 框按 Enter
                                if not otp_handled:
                                    try:
                                        otp.focus()
                                        time.sleep(0.3)
                                        otp.press("Enter", timeout=3000)
                                        print("  [login] OTP 框按 Enter")
                                        otp_handled = True
                                    except Exception:
                                        pass

                                # 再降级：表单提交
                                if not otp_handled:
                                    try:
                                        self.page.locator("form").first.press("Enter", timeout=3000)
                                        print("  [login] 表单按 Enter 提交")
                                        otp_handled = True
                                    except Exception:
                                        pass

                                if otp_handled:
                                    human_delay(4.0, 6.0)
                                    break

                                _otp_stuck_rounds += 1
                                if _otp_stuck_rounds >= 3:
                                    print(f"  [login] OTP 已填入但 {_otp_stuck_rounds} 轮无匹配按钮，放弃等待")
                                    break
                        except Exception:
                            pass
                        time.sleep(2)
                    if otp_handled:
                        break
            except Exception:
                continue

        # 最终检查
        time.sleep(3)
        final_url = self.page.url.lower()
        if ("sellercentral" in final_url and "signin" not in final_url
                and "mfa" not in final_url and "account-switcher" not in final_url):
            print("[login] 登录成功")
            return True

        print("[login] 登录未完成")
        return False
