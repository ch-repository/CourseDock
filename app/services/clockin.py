from __future__ import annotations

import requests

CLOCKIN_URL = "https://mg.commacube.com/api/Clockin/clockIn"
CLOCKIN_TIMEOUT = 10
# 固定参数，与线上已验证可用的 Postman 请求保持一致
CLOCKIN_PAYLOAD = {
    "user_id": 396,
    "address": "逗号立方购物公园",
    "location_result": "Normal",
    "remark": "",
    "img": "",
    "device_sign": "5d41402abc4b2a76b9719d911017c592",
    "company": 1,
}


class ClockInError(Exception):
    pass


def clock_in() -> None:
    try:
        response = requests.post(CLOCKIN_URL, json=CLOCKIN_PAYLOAD, timeout=CLOCKIN_TIMEOUT)
    except requests.RequestException as exc:
        raise ClockInError("无法连接打卡服务，请稍后重试") from exc
    try:
        data = response.json()
    except ValueError as exc:
        raise ClockInError("打卡服务返回异常，请稍后重试") from exc
    if not isinstance(data, dict):
        raise ClockInError("打卡服务返回异常，请稍后重试")
    if str(data.get("code")) == "1":
        return
    message = str(data.get("msg") or "").strip()
    raise ClockInError(message or "打卡失败，请稍后重试")
