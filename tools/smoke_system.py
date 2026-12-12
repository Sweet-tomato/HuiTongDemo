"""系统测试: 对运行中的容器做黑盒冒烟(纯 HTTP, 不依赖内部实现).

用法: python tools/smoke_system.py [base_url]   默认 http://127.0.0.1:8020
退出码非零即失败, 每条检查打印 PASS/FAIL. CI system-test 与 CD 部署验收共用.
"""

from __future__ import annotations

import base64
import io
import json
import sys
import urllib.request
import urllib.error

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8020").rstrip("/")
API = BASE + "/api/v1"
FAILURES: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))
    if not ok:
        FAILURES.append(name)


def req(method: str, path: str, token: str | None = None, data: bytes | None = None,
        ctype: str | None = None) -> tuple[int, object]:
    r = urllib.request.Request(API + path, data=data, method=method)
    if token:
        r.add_header("Authorization", "Bearer " + token)
    if ctype:
        r.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except Exception:
            return e.code, None
    except Exception as e:
        return 0, {"error": str(e)}


def main() -> int:
    # 1. 活性
    code, body = req("GET", "/health")
    check("health 200", code == 200, f"got {code}")

    # 2. 静态页: 控制台 + 两个前端原型
    for name, path in (("console", "/"), ("webadmin", "/static/webadmin.html"),
                       ("miniprogram", "/static/miniprogram.html")):
        try:
            with urllib.request.urlopen(BASE + path, timeout=10) as resp:
                check(f"static {name} 200", resp.status == 200)
        except Exception as e:
            check(f"static {name} 200", False, str(e))

    # 3. 登录
    body = urllib.parse.urlencode({"username": "cleaner@demo.local", "password": "Cleaner@123"}).encode()
    code, data = req("POST", "/auth/jwt/login", data=body, ctype="application/x-www-form-urlencoded")
    token = (data or {}).get("access_token") if isinstance(data, dict) else None
    check("login cleaner", code == 200 and bool(token), f"got {code}")
    if not token:
        return _done()

    # 4. 检测引擎真加载(不是 twin 降级); 模型是懒加载设计, warm=1 主动触发加载做黑盒验证
    code, data = req("GET", "/detector?warm=1", token)
    models = (data or {}).get("models") or []
    check("detector loaded", code == 200 and data.get("loaded") is True and len(models) >= 1,
          json.dumps(data)[:150] if isinstance(data, dict) else str(code))
    bin_color = (data or {}).get("bin_color") or {}
    check("bin_color loaded", bin_color.get("loaded") is True,
          str(bin_color.get("errors", "?"))[:120])

    # 5. 任务接口契约
    code, data = req("GET", "/tasks?role=cleaner", token)
    ok = code == 200 and isinstance(data, dict) and {"role", "count", "tasks"} <= set(data)
    check("tasks contract", ok, str(code))

    # 6. 全闭环: 有工单就走一遍 ack→handle(没有则跳过不算挂——模拟器迟早会产生)
    tasks = (data or {}).get("tasks") or []
    if tasks:
        cid = tasks[0]["id"]
        code, data = req("POST", f"/cases/{cid}/ack", token, data=b"{}", ctype="application/json")
        check("ack case", code == 200, f"{cid} got {code}")
        img = base64.b64encode(_jpeg()).decode()
        payload = json.dumps({"photo_base64": img}).encode()
        code, data = req("POST", f"/cases/{cid}/handle", token, data=payload, ctype="application/json")
        ok = code == 200 and isinstance(data, dict) and "passed" in data
        check("handle case closed-loop", ok, f"got {code}")
    else:
        print("SKIP closed-loop (暂无工单, 模拟器尚未产出)")

    return _done()


def _jpeg() -> bytes:
    try:
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (320, 240), (90, 120, 90)).save(buf, "JPEG")
        return buf.getvalue()
    except ImportError:
        # 容器冒烟在 runner 上跑, 无 PIL 时用最小合法 JPEG 也行——CI 会装依赖, 这里是双保险
        return base64.b64decode(
            "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAYEBQYFBAYGBQYHBwYIChAKCgkJChQODwwQFxQYGBcU"
            "FhYaHSUfGhsjHBYWICwgIyYnKSopGR8tMC0oMCUoKSj/2wBDAQcHBwoIChMKChMoGhYaKCgoKCgo"
            "KCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCj/wAARCADwAUADASIA"
            "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
            "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
            "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
            "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
            "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
            "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
            "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
            "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDEooor"
            "kOAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiii"
            "gAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKA"
            "CiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAK"
            "KKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAoo"
            "ooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiii"
            "gAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKA"
            "CiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAK"
            "KKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAoo"
            "ooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiii"
            "gAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKA"
            "CiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAK"
            "KKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAoo"
            "ooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiii"
            "gAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKA"
            "CiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAK"
            "KKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAoo"
            "ooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiii"
            "gAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKA"
            "CiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAK"
            "KKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAoo"
            "ooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiiigAooooAKKKKACiii"
            "gD//2Q=="
        )


def _done() -> int:
    if FAILURES:
        print(f"\n{len(FAILURES)} 项失败: {', '.join(FAILURES)}")
        return 1
    print("\n全部通过")
    return 0


if __name__ == "__main__":
    import urllib.parse  # noqa: E402  (顶部不引入, 保持 import 区整洁)
    sys.exit(main())
