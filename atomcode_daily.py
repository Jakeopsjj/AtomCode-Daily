#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AtomCode 免费 CodingPlan 自动领取

环境变量：
  ATOMCODE_TOKENS   多账号，换行或 & 分隔：
                    备注|access_token[|refresh_token[|expires_at[|created_at|expires_in]]]
  ATOMCODE_TOKEN    单账号 access_token
  ATOMCODE_REFRESH_TOKEN
  ATOMCODE_EXPIRES_AT
  ATOMCODE_AUTH_FILE
  ATOMCODE_STATE_FILE
  ATOMCODE_PROXY
  ATOMCODE_NO_NOTIFY=1

命令：
  python atomcode_daily.py
  python atomcode_daily.py --query
  python atomcode_daily.py --only 1
  python atomcode_daily.py --no-notify

依赖：requests
"""

import base64
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone

import requests
import urllib3

urllib3.disable_warnings()

try:
    sys.stdout.reconfigure(errors="replace")
except Exception:
    pass

BROKER_BASE = os.getenv("ATOMCODE_BROKER_BASE", "").strip().rstrip("/") or "https://acs.atomgit.com"
API_BASE = (
    os.getenv("ATOMCODE_CODINGPLAN_API_BASE", "").strip().rstrip("/")
    or "https://api.gitcode.com/api/v5"
)
REFRESH_PATH = "/oauth/refresh"
STATUS_PATH = "/coding-plan/status-v2"
CLAIM_PATH = "/coding-plan/claim-v2"
USER_AGENT = "checkin-daily/1.0"
TIERS = ("Max", "Pro", "Lite")
REFRESH_WINDOW_SEC = 3600
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.getenv("ATOMCODE_STATE_FILE", "").strip() or os.path.join(
    SCRIPT_DIR, "atomcode_state.json"
)


class AtomCodeError(Exception):
    pass


def log(message):
    print(str(message), flush=True)


def strip_bearer(token):
    text = str(token or "").strip()
    if text.lower().startswith("bearer "):
        text = text[7:].strip()
    return text


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except Exception:
        return default


def save_json(path, value):
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    temp = path + ".tmp"
    with open(temp, "w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temp, path)


def load_state():
    value = load_json(STATE_FILE, {})
    if not isinstance(value, dict):
        value = {}
    value.setdefault("accounts", {})
    return value


def parse_timestamp(value):
    if value is None:
        return 0
    if isinstance(value, (int, float)):
        number = float(value)
        if number <= 0:
            return 0
        return int(number * 1000) if number < 100000000000 else int(number)
    text = str(value).strip()
    if not text:
        return 0
    try:
        number = float(text)
        return int(number * 1000) if number < 100000000000 else int(number)
    except Exception:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return int(datetime.strptime(text[:19], fmt).timestamp() * 1000)
        except Exception:
            continue
    return 0


def first_text(record, keys):
    for key in keys:
        value = record.get(key)
        if value is not None and str(value).strip():
            return str(value).strip()
    return ""


def normalize_account(record, index):
    if not isinstance(record, dict):
        return None
    tokens = record.get("tokens") if isinstance(record.get("tokens"), dict) else {}
    user = record.get("user") if isinstance(record.get("user"), dict) else {}

    def pick(keys):
        value = first_text(record, keys)
        return value or first_text(tokens, keys)

    access = strip_bearer(
        pick(("accessToken", "access_token", "token"))
    )
    refresh = strip_bearer(
        pick(("refreshToken", "refresh_token"))
    )
    if not access and not refresh:
        return None
    user_id = pick(("userId", "user_id", "uid")) or first_text(user, ("id", "userId"))
    username = pick(("username", "userName")) or first_text(user, ("username", "name"))
    name = first_text(record, ("name", "nickname")) or username or user_id or (
        "账号%d" % index
    )
    expires_at = parse_timestamp(
        pick(("expiresAt", "expires_at"))
    )
    created_at = parse_timestamp(
        pick(("createdAt", "created_at"))
    )
    added_at = parse_timestamp(
        pick(("addedAt", "added_at"))
    )
    try:
        expires_in = int(float(pick(("expiresIn", "expires_in")) or 0))
    except Exception:
        expires_in = 0
    if not expires_at and expires_in > 0:
        basis = created_at or added_at
        if basis:
            expires_at = basis + expires_in * 1000
    key = user_id or username or name
    return {
        "name": name,
        "key": key,
        "user_id": user_id,
        "access_token": access,
        "refresh_token": refresh,
        "expires_at": expires_at,
    }


def load_accounts():
    accounts = []
    auth_file = os.getenv("ATOMCODE_AUTH_FILE", "").strip()
    if auth_file and os.path.isfile(auth_file):
        value = load_json(auth_file, None)
        if isinstance(value, dict) and isinstance(value.get("accounts"), list):
            value = value["accounts"]
        elif isinstance(value, dict):
            value = [value]
        if isinstance(value, list):
            for index, item in enumerate(value, 1):
                account = normalize_account(item, index)
                if account:
                    accounts.append(account)

    raw = os.getenv("ATOMCODE_TOKENS", "").strip()
    if raw:
        for line in re.split(r"[\r\n&]+", raw):
            line = line.strip()
            if not line:
                continue
            parts = [part.strip() for part in line.split("|")]
            if len(parts) < 2:
                log("跳过格式不正确的 AtomCode 账号")
                continue
            record = {
                "name": parts[0] or ("账号%d" % (len(accounts) + 1)),
                "access_token": parts[1],
                "refresh_token": parts[2] if len(parts) > 2 else "",
                "expires_at": parts[3] if len(parts) > 3 else "",
                "created_at": parts[4] if len(parts) > 4 else "",
                "expires_in": parts[5] if len(parts) > 5 else "",
            }
            account = normalize_account(record, len(accounts) + 1)
            if account:
                accounts.append(account)

    if not accounts:
        record = {
            "name": "账号1",
            "access_token": os.getenv("ATOMCODE_TOKEN", ""),
            "refresh_token": os.getenv("ATOMCODE_REFRESH_TOKEN", ""),
            "expires_at": os.getenv("ATOMCODE_EXPIRES_AT", ""),
        }
        account = normalize_account(record, 1)
        if account:
            accounts.append(account)
    return accounts


ATOMGIT_WEB_BASE = (
    os.getenv("ATOMCODE_ATOMGIT_WEB_BASE", "").strip().rstrip("/")
    or "https://web-api.atomgit.com"
)
ATOMGIT_SITE = "https://atomgit.com"
ATOMGIT_HOME_URL = "https://atomgit.com/?p=seo"
ATOMGIT_POINTS_URL = "https://atomgit.com/setting/points"
ATOMGIT_INVITE_URL = "https://atomgit.com/setting/points?type=invite"
ATOMGIT_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36"
)
ATOMGIT_STAR_PROJECT_ID = "8513439"
ATOMGIT_STAR_PROJECT_PATH = "mindspore/mindspore"
ATOMGIT_TASK_TYPES = (0, 1, 2, 3, 4, 5)
ATOMGIT_TASK_UNRECEIVED = 0
ATOMGIT_TASK_FINISHED = 1
ATOMGIT_TASK_UNFINISHED = 2
ATOMGIT_DAILY_TASK_IDS = {
    "signin": 1,
    "daily-invite-share": 77,
    "daily-view-recommended": 59,
    "daily-star-project": 62,
    "daily-update-project": 60,
    "month-use-atomcode": 107,
}
ATOMGIT_PAGE = {
    "points": (ATOMGIT_POINTS_URL, "成长中心"),
    "invite": (ATOMGIT_INVITE_URL, "成长中心"),
    "home": (ATOMGIT_HOME_URL, "AtomGit"),
}
ATOMGIT_QRCODE_BODY = {
    "custom_params": "utm_source=ic_p",
    "page": "pages/index/index",
    "env": "release",
}
ATOMGIT_INVITE_SHOW = {"module_name": "常规邀请_PC"}
ATOMGIT_INVITE_CLICK = {"button_name": "常规邀请_生成邀请图片_PC"}
ATOMGIT_HOT_MODULE = "推荐_今日热门"


def atomgit_headers(token, page=None):
    headers = {
        "accept": "application/json, text/plain, */*",
        "accept-language": "zh-CN",
        "origin": ATOMGIT_SITE,
        "referer": ATOMGIT_SITE + "/",
        "user-agent": ATOMGIT_UA,
        "x-platform": "web",
        "authorization": "Bearer " + str(token or ""),
    }
    if page in ATOMGIT_PAGE:
        uri, title = ATOMGIT_PAGE[page]
        headers.update(
            {
                "page-uri": requests.utils.quote(uri, safe="/"),
                "page-ref": requests.utils.quote(ATOMGIT_POINTS_URL, safe="/"),
                "page-title": requests.utils.quote(title),
                "gitcode-utm-source": "",
            }
        )
    return headers


def atomgit_task_status(task):
    try:
        return int(task.get("status"))
    except Exception:
        return ATOMGIT_TASK_UNFINISHED


def atomgit_task_id(task):
    value = task.get("task_id")
    if value is None:
        return ""
    return str(value).strip()


def atomgit_task_name(task):
    return str(task.get("name") or "").strip()


def atomgit_pick_hot_card(html):
    cards = []
    for match in re.finditer(r'<div\s+data-page="(\d+)"\s+data-idx="(\d+)"[^>]*>', html):
        head = html[match.start() : match.start() + 1500]
        link = re.search(
            r'href="https://atomgit\.com/([^"?#]+)\?source_module=home_hot_selection"',
            head,
        )
        if not link:
            continue
        page = int(match.group(1))
        idx = int(match.group(2))
        cards.append(
            {
                "path": link.group(1),
                "page": page,
                "idx": idx,
                "index": (page - 1) * 6 + idx,
            }
        )
    if not cards:
        return None
    for card in cards:
        if card["page"] == 2 and card["idx"] == 0:
            return card
    return cards[-1]


def atomgit_data_object(payload):
    node = payload
    for _ in range(6):
        if not isinstance(node, dict):
            return {}
        if isinstance(node.get("data"), dict):
            node = node["data"]
            continue
        return node
    return node if isinstance(node, dict) else {}


def atomgit_project_list(payload):
    node = payload
    for _ in range(6):
        if isinstance(node, list):
            return [item for item in node if isinstance(item, dict)]
        if not isinstance(node, dict):
            return []
        for key in ("projects", "content", "list", "items", "data"):
            if key in node:
                node = node[key]
                break
        else:
            return []
    return []


class AtomCodeClient:
    def __init__(self, account, state):
        self.state = state
        self.name = account["name"]
        self.key = account["key"]
        saved = (state.get("accounts") or {}).get(self.key, {})
        self.user_id = saved.get("user_id") or account.get("user_id", "")
        self.access_token = strip_bearer(
            saved.get("access_token") or account.get("access_token")
        )
        self.refresh_token = strip_bearer(
            saved.get("refresh_token") or account.get("refresh_token")
        )
        self.expires_at = int(saved.get("expires_at") or account.get("expires_at") or 0)
        self.session = requests.Session()
        self.session.verify = False
        proxy = os.getenv("ATOMCODE_PROXY", "").strip()
        if proxy:
            self.session.proxies.update({"http": proxy, "https": proxy})

    def save_tokens(self):
        self.state.setdefault("accounts", {})[self.key] = {
            "name": self.name,
            "user_id": self.user_id,
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "expires_at": self.expires_at,
            "updated_at": int(time.time()),
        }
        try:
            save_json(STATE_FILE, self.state)
        except Exception as exc:
            log("令牌状态保存失败：%s" % exc)

    def expiring(self):
        return bool(
            self.expires_at
            and self.expires_at - REFRESH_WINDOW_SEC * 1000 <= int(time.time() * 1000)
        )

    def refresh(self):
        if not self.refresh_token:
            raise AtomCodeError("access_token 已失效，且没有 refresh_token")
        try:
            response = self.session.post(
                BROKER_BASE + REFRESH_PATH,
                json={"refresh_token": self.refresh_token},
                headers={
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "User-Agent": USER_AGENT,
                },
                timeout=30,
            )
        except Exception as exc:
            raise AtomCodeError("令牌续期请求失败：%s" % exc)
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if response.status_code in (401, 403):
            raise AtomCodeError("refresh_token 已失效，请重新登录")
        if response.status_code < 200 or response.status_code >= 300:
            raise AtomCodeError("令牌续期失败 HTTP %s" % response.status_code)
        access = strip_bearer(payload.get("access_token"))
        if not access:
            raise AtomCodeError("令牌续期未返回 access_token")
        self.access_token = access
        rotated = strip_bearer(payload.get("refresh_token"))
        if rotated:
            self.refresh_token = rotated
        user = payload.get("user") if isinstance(payload.get("user"), dict) else {}
        self.user_id = (
            str(user.get("id") or payload.get("user_id") or self.user_id).strip()
        )
        try:
            expires_in = int(payload.get("expires_in") or 0)
        except Exception:
            expires_in = 0
        if expires_in > 0:
            self.expires_at = int(time.time() * 1000) + expires_in * 1000
        self.save_tokens()

    def request(self, method, path, body=None, what="请求"):
        if (not self.access_token or self.expiring()) and self.refresh_token:
            self.refresh()
        if not self.access_token:
            raise AtomCodeError("缺少 access_token")
        url = API_BASE + path
        headers = {
            "Authorization": "Bearer " + self.access_token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        }
        try:
            response = self.session.request(
                method, url, json=body, headers=headers, timeout=30
            )
        except Exception as exc:
            raise AtomCodeError("%s失败：%s" % (what, exc))
        if response.status_code in (401, 403) and self.refresh_token:
            self.refresh()
            headers["Authorization"] = "Bearer " + self.access_token
            try:
                response = self.session.request(
                    method, url, json=body, headers=headers, timeout=30
                )
            except Exception as exc:
                raise AtomCodeError("%s重试失败：%s" % (what, exc))
        try:
            payload = response.json()
        except Exception:
            payload = {"message": response.text[:240]}
        if response.status_code < 200 or response.status_code >= 300:
            message = payload.get("message") or payload.get("msg") or ""
            raise AtomCodeError(
                "%s失败 HTTP %s：%s" % (what, response.status_code, message)
            )
        return payload

    def atomgit_request(
        self,
        method,
        path,
        body=None,
        page=None,
        form=None,
        what="AtomGit 请求",
        allow_http_error=False,
    ):
        if (not self.access_token or self.expiring()) and self.refresh_token:
            self.refresh()
        if not self.access_token:
            raise AtomCodeError("缺少 access_token")
        url = ATOMGIT_WEB_BASE + path

        def headers_for():
            headers = atomgit_headers(self.access_token, page)
            if form is not None:
                headers["Content-Type"] = "application/x-www-form-urlencoded"
            elif body is not None:
                headers["Content-Type"] = "application/json"
            return headers

        def send():
            kwargs = {"headers": headers_for(), "timeout": 30}
            if form is not None:
                kwargs["data"] = form
            elif body is not None:
                kwargs["json"] = body
            return self.session.request(method, url, **kwargs)

        try:
            response = send()
        except Exception as exc:
            raise AtomCodeError("%s失败：%s" % (what, exc))
        if response.status_code in (401, 403) and self.refresh_token:
            self.refresh()
            try:
                response = send()
            except Exception as exc:
                raise AtomCodeError("%s重试失败：%s" % (what, exc))
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if response.status_code < 200 or response.status_code >= 300:
            if allow_http_error:
                return response.status_code, payload
            message = (
                payload.get("error_message")
                or payload.get("message")
                or payload.get("msg")
                or ""
            )
            raise AtomCodeError(
                "%s失败 HTTP %s：%s" % (what, response.status_code, message)
            )
        return payload

    def atomgit_report(self, event_id, body, page):
        path = "/api/v1/report?event_id=" + requests.utils.quote(
            str(event_id), safe=""
        )
        return self.atomgit_request(
            "POST", path, body=body, page=page, what="任务埋点上报"
        )

    def atomgit_fetch_home(self):
        try:
            response = self.session.get(
                ATOMGIT_HOME_URL,
                headers={
                    "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                    "accept-language": "zh-CN",
                    "referer": ATOMGIT_SITE + "/",
                    "user-agent": ATOMGIT_UA,
                },
                timeout=30,
            )
        except Exception as exc:
            raise AtomCodeError("首页请求失败：%s" % exc)
        if response.status_code < 200 or response.status_code >= 300:
            raise AtomCodeError("首页请求失败 HTTP %s" % response.status_code)
        return response.text or ""

    def atomgit_profile(self):
        last_error = None
        for path in ("/uc/api/v1/user/oauth/userInfo", "/api/v1/user/oauth/userInfo"):
            try:
                return self.atomgit_request("GET", path, what="用户资料")
            except AtomCodeError as exc:
                last_error = exc
        raise last_error or AtomCodeError("用户资料读取失败")

    def atomgit_sign_status(self):
        last_error = None
        for path in (
            "/uc/api/v1/task/v2/sign_status",
            "/uc/api/v1/task/sign_status",
        ):
            try:
                payload = self.atomgit_request("GET", path, what="签到状态")
                return atomgit_data_object(payload)
            except AtomCodeError as exc:
                last_error = exc
        raise last_error or AtomCodeError("签到状态读取失败")

    def atomgit_tasks(self):
        tasks = {}
        type_errors = []
        for task_type in ATOMGIT_TASK_TYPES:
            try:
                for page in range(1, 6):
                    payload = self.atomgit_request(
                        "GET",
                        "/uc/api/v1/task?page=%d&per_page=50&type=%d"
                        % (page, task_type),
                        what="任务列表",
                    )
                    data = payload.get("data") if isinstance(payload, dict) else None
                    content = data.get("content") if isinstance(data, dict) else None
                    if not isinstance(content, list):
                        break
                    for item in content:
                        if isinstance(item, dict) and item.get("task_id") is not None:
                            tasks[str(item["task_id"])] = item
                    try:
                        page_count = int(data.get("page_count") or 1)
                    except Exception:
                        page_count = 1
                    if page >= page_count:
                        break
            except AtomCodeError as exc:
                type_errors.append("type=%d: %s" % (task_type, exc))
                continue
        try:
            payload = self.atomgit_request(
                "GET", "/uc/api/v1/task/v2/uncompleted?limit=50", what="任务目录"
            )
            for key in ("daily_task", "starter_task", "normal_task"):
                for item in payload.get(key) or []:
                    if isinstance(item, dict) and item.get("task_id") is not None:
                        tid = str(item["task_id"])
                        if tid not in tasks:
                            tasks[tid] = item
                        else:
                            tasks[tid].update(
                                {k: v for k, v in item.items() if v is not None}
                            )
        except AtomCodeError:
            pass
        if not tasks and type_errors:
            raise AtomCodeError("；".join(type_errors[:3]))
        return list(tasks.values())

    def atomgit_unclaimed_total(self):
        payload = self.atomgit_request(
            "GET", "/uc/api/v1/task/total-unclaimed-rewards", what="待领取积分"
        )
        node = payload
        for _ in range(6):
            if isinstance(node, (int, float)) and not isinstance(node, bool):
                return int(node)
            if isinstance(node, dict) and "data" in node:
                node = node["data"]
                continue
            break
        return None

    def atomgit_projects(self):
        for path in (
            "/api/v2/projects/user/projects?page=1&per_page=20",
            "/api/v2/projects?page=1&per_page=20&own=1",
        ):
            try:
                payload = self.atomgit_request("GET", path, what="项目列表")
            except AtomCodeError:
                continue
            projects = atomgit_project_list(payload)
            if projects:
                return projects
        return []

    def atomgit_v5_request(self, method, path, body=None, what="v5 请求"):
        if (not self.access_token or self.expiring()) and self.refresh_token:
            self.refresh()
        url = API_BASE + path
        headers = {
            "Authorization": "Bearer " + self.access_token,
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": ATOMGIT_UA,
        }
        def send():
            return self.session.request(
                method, url, json=body, headers=headers, timeout=30
            )

        try:
            response = send()
        except Exception as exc:
            raise AtomCodeError("%s失败：%s" % (what, exc))
        if response.status_code in (401, 403) and self.refresh_token:
            self.refresh()
            headers["Authorization"] = "Bearer " + self.access_token
            try:
                response = send()
            except Exception as exc:
                raise AtomCodeError("%s重试失败：%s" % (what, exc))
        try:
            payload = response.json()
        except Exception:
            payload = {}
        if response.status_code < 200 or response.status_code >= 300:
            message = (
                payload.get("message") or payload.get("error_message") or ""
            )
            raise AtomCodeError(
                "%s失败 HTTP %s：%s" % (what, response.status_code, message)
            )
        return payload

    def atomgit_update_project(self):
        """更新自己的一个项目元数据，完成「每日更新项目」任务。"""
        projects = self.atomgit_projects()
        project = None
        override = os.getenv("ATOMCODE_UPDATE_REPO", "").strip()
        if override:
            for item in projects:
                pid = str(item.get("id") or item.get("project_id") or "")
                full = str(
                    item.get("full_name")
                    or item.get("human_name")
                    or item.get("path_with_namespace")
                    or ""
                )
                if override in (pid, full):
                    project = item
                    break
            if project is None and override.isdigit():
                project = {"id": override}
        if project is None:
            for item in projects:
                pid = item.get("id") or item.get("project_id")
                if pid:
                    project = item
                    break
        if project is None:
            raise AtomCodeError("没有可用于更新任务的项目（可设置 ATOMCODE_UPDATE_REPO）")
        project_id = project.get("id") or project.get("project_id")
        detail_payload = self.atomgit_request(
            "GET", "/api/v2/projects/%s" % project_id, what="项目详情"
        )
        detail = atomgit_data_object(detail_payload)
        body = {}
        for key in ("name", "description", "homepage"):
            if key in detail and detail[key] is not None:
                body[key] = detail[key]
        tags = detail.get("tag_list")
        if tags is None:
            tags = detail.get("tags")
        if tags is not None:
            body["tag_list"] = tags
        description = str(body.get("description") or "")
        if description.endswith(" "):
            body["description"] = description.rstrip(" ")
        else:
            body["description"] = description + " "
        self.atomgit_request(
            "PUT",
            "/api/v2/projects/%s" % project_id,
            body=body,
            what="更新项目",
        )
        return project, detail

    def atomgit_update_project_file(self, project, detail):
        """兜底：通过 v5 contents API 提交一次小文件更新（真实 commit）。"""
        owner = ""
        repo = ""
        full = str(
            detail.get("full_name")
            or detail.get("human_name")
            or project.get("full_name")
            or project.get("human_name")
            or ""
        )
        if "/" in full:
            owner, repo = full.split("/", 1)
        if not owner:
            namespace = detail.get("namespace")
            if isinstance(namespace, dict):
                owner = str(namespace.get("path") or namespace.get("name") or "")
            owner = owner or str(detail.get("owner") or "")
        repo = repo or str(
            detail.get("path") or detail.get("name") or project.get("path") or ""
        )
        if not owner or not repo:
            raise AtomCodeError("项目缺少 owner/repo，无法提交文件更新")
        file_path = "atomcode-daily.txt"
        base = "/repos/%s/%s/contents/%s" % (
            requests.utils.quote(owner, safe=""),
            requests.utils.quote(repo, safe=""),
            file_path,
        )
        sha = ""
        try:
            existing = self.atomgit_v5_request("GET", base, what="读取更新文件")
            if isinstance(existing, dict):
                sha = str(existing.get("sha") or "")
        except AtomCodeError:
            sha = ""
        content = time.strftime("updated %Y-%m-%d %H:%M:%S\\n")
        body = {
            "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
            "message": "chore: daily project update",
        }
        if sha:
            body["sha"] = sha
            self.atomgit_v5_request("PUT", base, body=body, what="提交文件更新")
        else:
            self.atomgit_v5_request("POST", base, body=body, what="创建更新文件")
        return True

    def atomgit_run_growth_tasks(self, query_only=False):
        errors = []
        score_before = None
        try:
            profile = atomgit_data_object(self.atomgit_profile())
            score_before = profile.get("score")
        except Exception as exc:
            errors.append("资料：%s" % str(exc)[:80])
        try:
            tasks = self.atomgit_tasks()
        except Exception as exc:
            return {
                "ok": False,
                "message": "任务中心读取失败：%s" % str(exc)[:120],
                "errors": errors,
            }
        if query_only:
            unfinished = [
                atomgit_task_name(t)
                for t in tasks
                if atomgit_task_status(t) == ATOMGIT_TASK_UNFINISHED
            ]
            return {
                "ok": True,
                "message": "任务中心：共 %d 项，未完成 %d 项%s"
                % (
                    len(tasks),
                    len(unfinished),
                    "（%s）" % "、".join(unfinished[:8]) if unfinished else "",
                ),
                "score_before": score_before,
                "errors": errors,
            }

        by_name = {}
        for task in tasks:
            name = atomgit_task_name(task)
            if name:
                by_name[name] = task

        def status_of(name):
            task = by_name.get(name)
            return atomgit_task_status(task) if task else None

        did = []
        update_info = None

        if status_of("signin") == ATOMGIT_TASK_UNFINISHED:
            try:
                sign = self.atomgit_sign_status()
                if sign.get("is_sign_in") is not True:
                    try:
                        self.atomgit_request(
                            "POST", "/uc/api/v1/task/sign-in", body={}, what="签到"
                        )
                    except AtomCodeError as exc:
                        if "已签到" not in str(exc):
                            raise
                    did.append("签到")
            except Exception as exc:
                errors.append("签到：%s" % str(exc)[:80])

        if status_of("daily-invite-share") == ATOMGIT_TASK_UNFINISHED:
            try:
                self.atomgit_report(
                    "score_task_go_to_complete", {"task_id": 77}, "points"
                )
                self.atomgit_report("page_show", ATOMGIT_INVITE_SHOW, "invite")
                self.atomgit_request(
                    "POST",
                    "/uc/api/v1/invite/miniprogram/qrcode",
                    body=ATOMGIT_QRCODE_BODY,
                    page="invite",
                    what="小程序码",
                )
                self.atomgit_report("page_click", ATOMGIT_INVITE_CLICK, "invite")
                did.append("分享")
            except Exception as exc:
                errors.append("分享：%s" % str(exc)[:80])

        if status_of("daily-view-recommended") == ATOMGIT_TASK_UNFINISHED:
            try:
                html = self.atomgit_fetch_home()
                card = atomgit_pick_hot_card(html)
                if not card:
                    raise AtomCodeError("首页热门板块没有解析到项目")
                simple = self.atomgit_request(
                    "GET",
                    "/api/v2/projects/%s/simple"
                    % requests.utils.quote(card["path"], safe=""),
                    what="项目信息",
                )
                repo_id = simple.get("id") or atomgit_data_object(simple).get("id")
                if not repo_id:
                    raise AtomCodeError("热门项目缺少 id")
                self.atomgit_report(
                    "score_task_go_to_complete", {"task_id": 59}, "points"
                )
                self.atomgit_report("pageview", {}, "home")
                self.atomgit_report(
                    "PC_PageClick",
                    {
                        "repo_id": repo_id,
                        "module_name": ATOMGIT_HOT_MODULE,
                        "page": card["page"],
                        "repo_index": card["index"],
                        "Project_card_star": "card",
                    },
                    "home",
                )
                did.append("查看热门")
            except Exception as exc:
                errors.append("查看热门：%s" % str(exc)[:80])

        if status_of("daily-star-project") == ATOMGIT_TASK_UNFINISHED:
            try:
                self.atomgit_request(
                    "POST",
                    "/api/v2/projects/%s/star" % ATOMGIT_STAR_PROJECT_ID,
                    body={},
                    what="Star 项目",
                )
                did.append("Star")
            except Exception as exc:
                errors.append("Star：%s" % str(exc)[:80])

        if status_of("daily-update-project") == ATOMGIT_TASK_UNFINISHED:
            try:
                update_info = self.atomgit_update_project()
                did.append("更新项目")
            except Exception as exc:
                errors.append("更新项目：%s" % str(exc)[:100])

        if status_of("guided-bubble-bonus-pc") != ATOMGIT_TASK_FINISHED:
            try:
                self.atomgit_request(
                    "POST",
                    "/uc/api/v1/task/complete-guide-task-pc",
                    body={},
                    what="新手引导任务",
                )
                did.append("引导任务")
            except Exception as exc:
                errors.append("引导任务：%s" % str(exc)[:80])

        if did:
            time.sleep(1.5)
        try:
            tasks = self.atomgit_tasks()
        except Exception as exc:
            errors.append("任务回读：%s" % str(exc)[:80])

        by_name = {}
        for task in tasks:
            name = atomgit_task_name(task)
            if name:
                by_name[name] = task

        def status_after(name):
            task = by_name.get(name)
            return atomgit_task_status(task) if task else None

        # Star 兜底：取消收藏再重新收藏
        if (
            "Star" in did
            and status_after("daily-star-project") == ATOMGIT_TASK_UNFINISHED
        ):
            try:
                self.atomgit_request(
                    "POST",
                    "/api/v2/projects/%s/unstar" % ATOMGIT_STAR_PROJECT_ID,
                    body={},
                    what="取消 Star",
                )
                self.atomgit_request(
                    "POST",
                    "/api/v2/projects/%s/star" % ATOMGIT_STAR_PROJECT_ID,
                    body={},
                    what="重新 Star",
                )
            except Exception as exc:
                errors.append("Star 兜底：%s" % str(exc)[:80])

        # 更新项目兜底：提交一次文件更新
        if (
            "更新项目" in did
            and status_after("daily-update-project") == ATOMGIT_TASK_UNFINISHED
            and update_info is not None
        ):
            try:
                self.atomgit_update_project_file(*update_info)
                time.sleep(1.5)
                try:
                    tasks = self.atomgit_tasks()
                except Exception:
                    pass
            except Exception as exc:
                errors.append("更新项目兜底：%s" % str(exc)[:100])

        # 兜底动作后再回读一次任务状态，避免漏领新完成的奖励
        try:
            tasks = self.atomgit_tasks()
        except Exception:
            pass

        # 领取已完成任务的奖励（一键领取，失败再逐项领取）
        has_claimable = any(
            atomgit_task_status(t) == ATOMGIT_TASK_UNRECEIVED for t in tasks
        )
        try:
            unclaimed = self.atomgit_unclaimed_total()
        except Exception:
            unclaimed = None
        claimed_all = False
        if (unclaimed and unclaimed > 0) or has_claimable:
            try:
                result = self.atomgit_request(
                    "POST", "/uc/api/v1/task/claim-all", body={}, what="一键领取"
                )
                claimed_all = result is True or (
                    isinstance(result, dict)
                    and (
                        result.get("data") is True
                        or result.get("success") is True
                    )
                )
            except Exception as exc:
                errors.append("一键领取：%s" % str(exc)[:80])
            if not claimed_all:
                for task in tasks:
                    if atomgit_task_status(task) != ATOMGIT_TASK_UNRECEIVED:
                        continue
                    tid = atomgit_task_id(task)
                    if not tid:
                        continue
                    try:
                        self.atomgit_request(
                            "POST",
                            "/uc/api/v1/task/%s/points" % tid,
                            body={},
                            what="领取任务奖励",
                        )
                    except Exception as exc:
                        errors.append("领取 %s：%s" % (tid, str(exc)[:60]))

        try:
            final_tasks = self.atomgit_tasks()
        except Exception:
            final_tasks = tasks
        finished = [
            atomgit_task_name(t)
            for t in final_tasks
            if atomgit_task_status(t) == ATOMGIT_TASK_FINISHED
        ]
        pending = [
            atomgit_task_name(t)
            for t in final_tasks
            if atomgit_task_status(t) == ATOMGIT_TASK_UNRECEIVED
        ]
        unfinished = [
            atomgit_task_name(t)
            for t in final_tasks
            if atomgit_task_status(t) == ATOMGIT_TASK_UNFINISHED
        ]
        score_after = None
        try:
            score_after = atomgit_data_object(
                self.atomgit_profile()
            ).get("score")
        except Exception:
            pass
        parts = ["任务中心：已领取/完成 %d 项" % len(finished)]
        if pending:
            parts.append("待领取 %d 项" % len(pending))
        if unfinished:
            parts.append(
                "未完成 %d 项%s"
                % (
                    len(unfinished),
                    "（%s）" % "、".join(unfinished[:6]) if unfinished else "",
                )
            )
        if errors:
            parts.append("异常：%s" % "；".join(errors[:3]))
        return {
            "ok": True,
            "message": "，".join(parts),
            "finished": finished,
            "pending": pending,
            "unfinished": unfinished,
            "did": did,
            "score_before": score_before,
            "score_after": score_after,
            "errors": errors,
        }

    def status(self):
        return self.request("GET", STATUS_PATH, what="套餐状态查询")

    def claim(self, tier):
        return self.request(
            "POST", CLAIM_PATH, body={"plan_type": tier}, what="%s 档领取" % tier
        )


def active_plan(status):
    plan = status.get("codingplan_free") if isinstance(status, dict) else None
    if not isinstance(plan, dict):
        return None
    name = str(plan.get("plan_name") or "").strip()
    expires_at = str(plan.get("expires_at") or "").strip()
    try:
        remaining = int(plan.get("remaining_days") or 0)
    except Exception:
        remaining = 0
    expiry_ts = None
    if expires_at:
        try:
            text = expires_at[:-1] + "+00:00" if expires_at.endswith("Z") else expires_at
            expiry = datetime.fromisoformat(text)
            if expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=timezone(timedelta(hours=8)))
            expiry_ts = expiry.timestamp()
        except Exception:
            expiry_ts = None
    # 有可解析的到期时间时以它为准；缺失/不可解析时才用 remaining_days。
    # 旧实现只看 expires_at 非空，过期套餐也会被当成有效，永远不会续领。
    active = expiry_ts > time.time() if expiry_ts is not None else remaining > 0
    if not active:
        return None
    return name, expires_at, remaining


def plan_tier(status):
    """从 status-v2 的套餐名或 plan_type 中识别 Max / Pro / Lite。"""
    plan = status.get("codingplan_free") if isinstance(status, dict) else None
    name = ""
    if isinstance(plan, dict):
        name = str(plan.get("plan_name") or "").strip()
    if not name and isinstance(status, dict):
        name = str(status.get("plan_type") or status.get("planType") or "").strip()
    lowered = name.lower()
    for tier in TIERS:
        if tier.lower() in lowered:
            return tier
    return ""


def verified_plan(status):
    """返回同时具备有效套餐和可识别档位的 status-v2 证据。"""
    plan = active_plan(status)
    tier = plan_tier(status)
    if not plan or not tier:
        return None
    name, expires_at, remaining = plan
    return tier, name, expires_at, remaining


def describe_plan(status, prefix):
    confirmed = verified_plan(status)
    if not confirmed:
        return ""
    tier, name, expires_at, remaining = confirmed
    text = "%s（%s 档" % (prefix, tier)
    if name:
        text += "：%s" % name
    text += "）"
    if remaining > 0:
        text += "，剩余 %s 天" % remaining
    elif expires_at:
        text += "，到期 %s" % expires_at
    quota = quota_summary(status)
    if quota:
        text += "；" + quota
    return text


def quota_summary(status):
    windows = status.get("rate_limit_windows") if isinstance(status, dict) else None
    if not isinstance(windows, list):
        return ""
    for item in windows:
        if not isinstance(item, dict):
            continue
        try:
            show = int(item.get("show_enable") or 0)
            limit = int(item.get("call_limit") or 0)
            used = int(item.get("calls_used") or 0)
            hours = int(item.get("window_hours") or 0)
        except Exception:
            continue
        if show != 1 or limit <= 0:
            continue
        text = "已用 %s/%s 次" % (used, limit)
        if hours > 0:
            text += "（每 %s 小时滚动）" % hours
        reset = str(item.get("reset_at_display") or "").strip()
        if reset:
            text += "，%s 重置" % reset
        return text
    return ""


def classify_claim(payload):
    message = str(payload.get("message") or payload.get("msg") or "").strip()
    plan_name = str(payload.get("plan_name") or payload.get("planName") or "").strip()
    if payload.get("duplicate") is True:
        return "held", message, plan_name
    if payload.get("success") is True:
        return "granted", message, plan_name
    return "refused", message, plan_name


def _growth_message(client, query_only=False):
    runner = getattr(client, "atomgit_run_growth_tasks", None)
    if not callable(runner):
        return ""
    try:
        result = runner(query_only=query_only)
    except Exception as exc:
        return "任务中心：%s" % str(exc)[:120]
    return str(result.get("message") or "")


def _with_growth(message, growth_message):
    if growth_message:
        return message + "；" + growth_message
    return message


def run_account(client, query_only=False):
    status = client.status()
    growth_message = _growth_message(client, query_only=query_only)
    if verified_plan(status):
        return True, _with_growth(describe_plan(status, "套餐有效"), growth_message)
    if query_only:
        return True, _with_growth(
            "当前没有有效套餐，下次执行会尝试领取", growth_message
        )

    refusals = []
    for tier in TIERS:
        payload = client.claim(tier)
        verdict, message, plan_name = classify_claim(payload)
        if verdict in ("held", "granted"):
            receipt = message or (
                "已持有 %s 档套餐，无需重复领取" % tier
                if verdict == "held"
                else "已领取 %s 档免费套餐" % tier
            )
            if plan_name:
                receipt += "（%s）" % plan_name
            try:
                readback = client.status()
            except AtomCodeError as error:
                return False, _with_growth(
                    "领取回执：%s；但 status-v2 回读失败，结果待确认：%s"
                    % (receipt, error),
                    growth_message,
                )
            if not verified_plan(readback):
                return False, _with_growth(
                    "领取回执：%s；status-v2 已回读，但未确认 Max/Pro/Lite "
                    "套餐生效或有效期可读" % receipt,
                    growth_message,
                )
            prefix = "已持有，状态回读确认" if verdict == "held" else "领取成功，状态回读确认"
            return True, _with_growth(
                describe_plan(readback, prefix), growth_message
            )
        if message:
            refusals.append("%s: %s" % (tier, message))
    if refusals:
        return False, _with_growth(
            "三档均未领取：" + "；".join(refusals), growth_message
        )
    return False, _with_growth(
        "三档免费套餐均未领取（上游未说明原因）", growth_message
    )


def post_json(url, payload):
    try:
        response = requests.post(url, json=payload, timeout=15, verify=False)
        response.raise_for_status()
        return True
    except Exception as exc:
        log("推送失败：%s" % exc)
        return False


def notify(text, title="AtomCode 套餐"):
    if os.getenv("ATOMCODE_NO_NOTIFY", "").strip() == "1":
        return
    content = text[:1800]
    token = os.getenv("PLUSPLUS_TOKEN", "").strip()
    if token:
        post_json(
            "https://www.pushplus.plus/send",
            {"token": token, "title": title, "content": content, "template": "txt"},
        )
    bark = os.getenv("BARK_URL", "").strip()
    if bark:
        post_json(
            bark.rstrip("/") + "/" + requests.utils.quote(title, safe=""),
            {"body": content},
        )
    wecom = os.getenv("WECOM_WEBHOOK", "").strip() or os.getenv("QYWX_TOKEN", "").strip()
    if wecom:
        if "key=" not in wecom and "/send?" not in wecom:
            wecom = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=" + wecom
        post_json(wecom, {"msgtype": "text", "text": {"content": title + "\n" + content}})
    ding = os.getenv("DINGTALK_WEBHOOK", "").strip()
    if ding:
        post_json(ding, {"msgtype": "text", "text": {"content": title + "\n" + content}})


def main():
    only = ""
    query_only = False
    no_notify = os.getenv("ATOMCODE_NO_NOTIFY", "").strip() == "1"
    args = sys.argv[1:]
    for index, arg in enumerate(args):
        if arg == "--only" and index + 1 < len(args):
            only = args[index + 1]
        elif arg == "--query":
            query_only = True
        elif arg == "--no-notify":
            no_notify = True

    accounts = load_accounts()
    if not accounts:
        log("未配置 ATOMCODE_TOKENS 或 ATOMCODE_TOKEN。")
        return 1
    state = load_state()
    lines = []
    succeeded = 0
    selected = 0
    for index, account in enumerate(accounts, 1):
        if only and str(index) != str(only):
            continue
        selected += 1
        client = AtomCodeClient(account, state)
        try:
            ok, message = run_account(client, query_only=query_only)
            succeeded += 1 if ok else 0
            line = "%s %s：%s" % ("成功" if ok else "失败", client.name, message)
        except Exception as exc:
            line = "失败 %s：%s" % (client.name, str(exc)[:240])
        lines.append(line)
        log(line)
        if index < len(accounts):
            time.sleep(1.0)
    if selected == 0:
        log("没有匹配的账号")
        return 1
    summary = "\n".join(lines)
    log("\n===== AtomCode 套餐汇总 =====\n" + summary)
    if not no_notify:
        notify(summary)
    return 0 if succeeded else 1


if __name__ == "__main__":
    sys.exit(main())
