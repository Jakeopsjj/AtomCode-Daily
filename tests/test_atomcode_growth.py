import json
import sys
import unittest
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _loader import load_script


AC = load_script("atomcode_daily_growth", "atomcode_daily.py")


class FakeResponse:
    def __init__(self, payload=None, status_code=200, text=""):
        self.payload = payload
        self.status_code = status_code
        self.text = text or json.dumps(payload or {}, ensure_ascii=False)

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.verify = False
        self.proxies = {}

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.handler(method, url, kwargs)

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)


def make_client(handler):
    account = {
        "name": "fixture",
        "key": "fixture",
        "access_token": "tok-fixture",
        "refresh_token": "",
        "expires_at": 0,
        "user_id": "88",
    }
    client = AC.AtomCodeClient(account, {"accounts": {}})
    client.session = FakeSession(handler)
    return client


TASK_IDS = [1, 77, 59, 62, 60, 107]
TASK_NAMES = [
    "signin",
    "daily-invite-share",
    "daily-view-recommended",
    "daily-star-project",
    "daily-update-project",
    "month-use-atomcode",
]


def make_task_list(status):
    return [
        {
            "task_id": TASK_IDS[i],
            "name": TASK_NAMES[i],
            "status": status,
            "score": 10,
            "cn_name": TASK_NAMES[i],
        }
        for i in range(len(TASK_NAMES))
    ]


class AtomCodeGrowthTests(unittest.TestCase):
    def test_pick_hot_card_prefers_page2_idx0(self):
        html = (
            '<div data-page="1" data-idx="0">'
            '<a href="https://atomgit.com/a/b?source_module=home_hot_selection">x</a></div>'
            '<div data-page="2" data-idx="0">'
            '<a href="https://atomgit.com/c/d?source_module=home_hot_selection">y</a></div>'
        )
        card = AC.atomgit_pick_hot_card(html)
        self.assertEqual(card["path"], "c/d")
        self.assertEqual(card["index"], 6)
        self.assertIsNone(AC.atomgit_pick_hot_card("<html></html>"))

    def test_atomgit_headers_include_page_context(self):
        headers = AC.atomgit_headers("tok", "invite")
        self.assertEqual(headers["x-platform"], "web")
        self.assertEqual(headers["authorization"], "Bearer tok")
        self.assertIn("page-uri", headers)
        self.assertIn("page-ref", headers)
        self.assertEqual(headers["page-title"], "%E6%88%90%E9%95%BF%E4%B8%AD%E5%BF%83")

    def test_growth_tasks_run_all_daily_steps_and_claim(self):
        state = {"task_reads": 0, "signed": False, "claimed": False}

        def handler(method, url, kwargs):
            parts = urlsplit(url)
            path = parts.path
            query = parts.query
            if path == "/api/v5/coding-plan/status-v2":
                return FakeResponse(
                    {
                        "codingplan_free": {
                            "plan_name": "Max",
                            "expires_at": "2099-01-01T00:00:00Z",
                            "remaining_days": 30,
                        }
                    }
                )
            if path.endswith("/user/oauth/userInfo"):
                return FakeResponse({"data": {"score": 130 if state["claimed"] else 100}})
            if path == "/uc/api/v1/task" and query.startswith("page=1&per_page=50&type=1"):
                state["task_reads"] += 1
                status = 2 if state["task_reads"] == 1 else (0 if state["task_reads"] == 2 else 1)
                return FakeResponse(
                    {"data": {"content": make_task_list(status), "page_count": 1, "total": 6}}
                )
            if path == "/uc/api/v1/task":
                return FakeResponse({"data": {"content": [], "page_count": 1, "total": 0}})
            if path == "/uc/api/v1/task/v2/uncompleted":
                return FakeResponse({"daily_task": [], "starter_task": [], "normal_task": []})
            if path == "/uc/api/v1/task/v2/sign_status":
                return FakeResponse({"is_sign_in": state["signed"], "award_index": 0, "scores": [7]})
            if path == "/uc/api/v1/task/sign-in":
                state["signed"] = True
                return FakeResponse({})
            if parts.netloc == "atomgit.com" and parts.query == "p=seo":
                return FakeResponse(
                    {},
                    text=(
                        '<div data-page="2" data-idx="0">'
                        '<a href="https://atomgit.com/foo/bar?source_module=home_hot_selection">x</a>'
                        '</div>'
                    ),
                )
            if path == "/api/v1/report":
                return FakeResponse({"code": 0})
            if path == "/uc/api/v1/invite/miniprogram/qrcode":
                return FakeResponse({"code": 0})
            if path == "/api/v2/projects/foo%2Fbar/simple":
                return FakeResponse({"id": 123})
            if path == "/api/v2/projects/8513439/star":
                return FakeResponse({})
            if path == "/api/v2/projects/user/projects":
                return FakeResponse({"data": {"projects": [{"id": 555, "full_name": "me/demo"}]}})
            if path == "/api/v2/projects/555":
                if method == "PUT":
                    return FakeResponse({"code": 200})
                return FakeResponse(
                    {"data": {"id": 555, "name": "demo", "description": "old", "tag_list": []}}
                )
            if path == "/uc/api/v1/task/total-unclaimed-rewards":
                return FakeResponse({"data": 10})
            if path == "/uc/api/v1/task/claim-all":
                state["claimed"] = True
                return FakeResponse({"data": True})
            if path == "/uc/api/v1/task/complete-guide-task-pc":
                return FakeResponse({})
            return FakeResponse({})

        client = make_client(handler)
        result = client.atomgit_run_growth_tasks()
        self.assertTrue(result["ok"])
        self.assertIn("已领取/完成 6 项", result["message"])
        self.assertIn("签到", result["did"])
        self.assertIn("分享", result["did"])
        self.assertIn("查看热门", result["did"])
        self.assertIn("Star", result["did"])
        self.assertIn("更新项目", result["did"])
        urls = [call[1] for call in client.session.calls]
        self.assertTrue(any(u.endswith("/uc/api/v1/task/sign-in") for u in urls))
        self.assertTrue(any("/invite/miniprogram/qrcode" in u for u in urls))
        self.assertTrue(any(u.endswith("/api/v2/projects/8513439/star") for u in urls))
        self.assertTrue(any(u.endswith("/uc/api/v1/task/claim-all") for u in urls))
        self.assertTrue(
            any(
                call[0] == "PUT" and call[1].endswith("/api/v2/projects/555")
                for call in client.session.calls
            )
        )

    def test_run_account_appends_growth_task_message(self):
        class Client:
            def status(self):
                return {
                    "codingplan_free": {
                        "plan_name": "CodingPlan Max",
                        "expires_at": "2099-01-01T00:00:00Z",
                        "remaining_days": 30,
                    }
                }

            def atomgit_run_growth_tasks(self, query_only=False):
                return {"ok": True, "message": "任务中心：已领取/完成 3 项"}

        ok, message = AC.run_account(Client())
        self.assertTrue(ok)
        self.assertIn("套餐有效", message)
        self.assertIn("任务中心：已领取/完成 3 项", message)

    def test_growth_tasks_query_only_does_not_write(self):
        def handler(method, url, kwargs):
            path = urlsplit(url).path
            if path.endswith("/user/oauth/userInfo"):
                return FakeResponse({"data": {"score": 100}})
            if path == "/uc/api/v1/task":
                return FakeResponse(
                    {"data": {"content": make_task_list(2), "page_count": 1, "total": 6}}
                )
            if path == "/uc/api/v1/task/v2/uncompleted":
                return FakeResponse({"daily_task": [], "starter_task": [], "normal_task": []})
            return FakeResponse({})

        client = make_client(handler)
        result = client.atomgit_run_growth_tasks(query_only=True)
        self.assertTrue(result["ok"])
        self.assertIn("未完成 6 项", result["message"])
        methods = [call[0] for call in client.session.calls]
        self.assertNotIn("PUT", methods)
        self.assertNotIn("POST", methods)


if __name__ == "__main__":
    unittest.main()
