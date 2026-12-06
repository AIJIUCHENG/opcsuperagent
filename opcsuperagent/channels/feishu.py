"""飞书信道（事件回调方式，文章 §4.2 多信道）：只用标准库。

进来：飞书把事件 POST 到云端的 /feishu/event（在飞书开发者后台“事件与回调”里填这个地址）。
  - url_verification：保存地址时飞书发来的校验，原样回 challenge。
  - im.message.receive_v1：一条消息 → 一个 Trigger。话题 = 回复链的根消息；私聊和 @机器人 算“对着 Agent 说”。
  - 用 Verification Token 校验事件；Encrypt Key 要留空（标准库没有 AES，加密的事件会被拒绝并在面板上说明）。
出去：用应用的 App ID / App Secret 换 tenant_access_token，回复到原消息下面。

身份：飞书 open_id 等于配置里的 owner_open_id 的人，在系统里就是 owner（允许名单里的你）；
其他人记作“飞书:open_id 后 8 位”，默认不能派活，要在“门禁与研判”里加进允许名单。"""
import hmac
import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections import OrderedDict

from ..domain import Trigger
from .base import PURPOSES, Channel
from .style import IM

API = "https://open.feishu.cn/open-apis"


class FeishuChannel(Channel):
    source = "feishu"
    style = IM

    def __init__(self, app_id, app_secret, verification_token, owner_open_id="", owner="JIUCHENG", post=None, api=API):
        self.app_id, self.app_secret, self.vt = app_id or "", app_secret or "", verification_token or ""
        self.owner_open_id, self.owner, self.api = owner_open_id or "", owner, api.rstrip("/")
        self.post = post or self._post                  # 测试时换成假的飞书
        self.on_trigger = None                          # 云端挂上 engine.receive
        self.lock = threading.Lock()
        self.seen = OrderedDict()                       # event_id 去重：飞书没收到 200 会重发
        self._tok, self._tok_exp, self.bot = "", 0.0, None
        self.stats = {"events": 0, "messages": 0, "replies": 0, "errors": 0, "rejected": 0,
                      "last_event": 0.0, "last_reply": 0.0, "last_ok": 0.0, "last_error": "", "last_error_at": 0.0}

    # ---- 进来
    def handle_event(self, raw):
        """飞书回调。返回 (状态码, dict)。要在 3 秒内回 200，消息本身放到后台处理。"""
        try:
            b = json.loads(raw or b"{}")
        except ValueError:
            return 400, {"error": "body 不是 JSON"}
        if "encrypt" in b:
            self._err("飞书发来的事件是加密的：请在飞书开发者后台“事件与回调 → 加密策略”里把 Encrypt Key 清空（本系统用 Verification Token 校验）")
            self.stats["rejected"] += 1
            return 400, {"error": "encrypted events not supported; clear Encrypt Key"}
        if b.get("type") == "url_verification":         # 保存请求地址时的校验
            if self.vt and not hmac.compare_digest(str(b.get("token", "")), self.vt):
                self._err("飞书地址校验的 Verification Token 和这里配置的不一样")
                return 403, {"error": "bad token"}
            self.stats["last_ok"] = time.time()
            return 200, {"challenge": b.get("challenge", "")}
        h = b.get("header") or {}
        if not self.vt:
            self._err("收到了飞书事件，但这里还没配置 Verification Token，先拒绝")
            self.stats["rejected"] += 1
            return 403, {"error": "verification token not configured"}
        if not hmac.compare_digest(str(h.get("token", "")), self.vt):
            self.stats["rejected"] += 1
            self._err("飞书事件的 Verification Token 对不上：检查飞书后台和这里填的是不是同一个")
            return 403, {"error": "bad token"}
        eid = h.get("event_id") or ""
        with self.lock:
            self.stats["events"] += 1
            self.stats["last_event"] = self.stats["last_ok"] = time.time()
            if eid in self.seen:
                return 200, {}
            self.seen[eid] = time.time()
            while len(self.seen) > 2000:
                self.seen.popitem(last=False)
        if h.get("event_type") == "im.message.receive_v1":
            t = self.to_trigger(b.get("event") or {})
            if t and self.on_trigger:
                threading.Thread(target=self._deliver, args=(t,), daemon=True).start()
        return 200, {}

    def _deliver(self, t):
        try:
            self.on_trigger(t)
        except Exception as ex:                          # noqa: BLE001
            self._err(f"处理飞书消息出错：{ex!r}")

    def to_trigger(self, ev):
        msg, sender = ev.get("message") or {}, ev.get("sender") or {}
        mid = msg.get("message_id")
        if not mid:
            return None
        open_id = ((sender.get("sender_id") or {}).get("open_id")) or ""
        bot_id = (self.bot_info() or {}).get("open_id", "")
        mentions = msg.get("mentions") or []
        text = _text(msg.get("message_type"), msg.get("content") or "{}")
        at_bot = False
        for m in mentions:
            mine = (bot_id and (m.get("id") or {}).get("open_id") == bot_id) or (not bot_id and len(mentions) == 1)
            at_bot = at_bot or bool(mine)
            text = text.replace(m.get("key", "\0"), "" if mine else "@" + (m.get("name") or ""))
        p2p = msg.get("chat_type") == "p2p"
        actor = self.owner if (self.owner_open_id and open_id == self.owner_open_id) else "飞书:" + open_id[-8:]
        with self.lock:
            self.stats["messages"] += 1
        return Trigger(self.source, "fs:" + (msg.get("root_id") or mid), actor, text.strip(),
                       addressed=p2p or at_bot, is_person=sender.get("sender_type", "user") == "user", ref=mid,
                       scope="dm" if p2p else "chat:" + (msg.get("chat_id") or ""))

    # ---- 出去
    def reply(self, thread, purpose, text, reply_to=""):
        assert purpose in PURPOSES
        target = reply_to if reply_to and not reply_to.startswith("fsr-") else thread[3:] if thread.startswith("fs:") else ""
        ref = "fsr-" + uuid.uuid4().hex[:10]
        if target:
            threading.Thread(target=self._send, args=(target, text), daemon=True).start()
        return ref

    def notify_owner(self, text):
        """私信 owner（事件信道用）：没有填 owner 的 open_id 就不发。"""
        if self.owner_open_id:
            threading.Thread(target=self._dm, args=(self.owner_open_id, text), daemon=True).start()

    def _dm(self, open_id, text):
        try:
            r = self.post(f"{self.api}/im/v1/messages?receive_id_type=open_id",
                          {"receive_id": open_id, "msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False)}, self.token())
            if r.get("code") not in (0, None):
                raise RuntimeError(f"飞书返回 {r.get('code')}：{r.get('msg')}")
            with self.lock:
                self.stats["replies"] += 1
                self.stats["last_reply"] = time.time()
        except Exception as ex:                          # noqa: BLE001
            self._err(f"给你发飞书私信失败：{ex}")

    def _send(self, message_id, text):
        try:
            r = self.post(f"{self.api}/im/v1/messages/{message_id}/reply",
                          {"msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False)}, self.token())
            if r.get("code") not in (0, None):
                raise RuntimeError(f"飞书返回 {r.get('code')}：{r.get('msg')}")
            with self.lock:
                self.stats["replies"] += 1
                self.stats["last_reply"] = time.time()
        except Exception as ex:                          # noqa: BLE001
            self._err(f"往飞书发回复失败：{ex}")

    def token(self):
        if self._tok and time.time() < self._tok_exp - 120:
            return self._tok
        r = self.post(f"{self.api}/auth/v3/tenant_access_token/internal", {"app_id": self.app_id, "app_secret": self.app_secret}, None)
        if r.get("code") != 0:
            raise RuntimeError(f"换 tenant_access_token 失败（{r.get('code')}：{r.get('msg')}）：检查 App ID / App Secret")
        self._tok, self._tok_exp = r["tenant_access_token"], time.time() + int(r.get("expire", 7200))
        return self._tok

    def bot_info(self):
        """机器人自己的 open_id 和名字（判断群里是不是 @ 了它）。拿不到就返回 None，按“只 @ 了一个人”判断。"""
        if self.bot is None and self.app_id and self.app_secret:
            try:
                r = self.post(f"{self.api}/bot/v3/info", None, self.token())
                self.bot = r.get("bot") or {}
            except Exception as ex:                      # noqa: BLE001
                self._err(f"读机器人信息失败：{ex}")
                self.bot = {}
        return self.bot

    def check(self):
        """配置检查：凭据能不能换到 token、机器人叫什么。给配置向导用。"""
        if not (self.app_id and self.app_secret):
            return {"ok": False, "text": "还没填 App ID / App Secret"}
        try:
            self._tok, self.bot = "", None
            self.token()
            b = self.bot_info() or {}
            return {"ok": True, "text": f"凭据有效，机器人「{b.get('app_name') or '（名字没读到）'}」"}
        except Exception as ex:                          # noqa: BLE001
            return {"ok": False, "text": str(ex)}

    def view(self):
        with self.lock:
            return {"configured": bool(self.app_id and self.app_secret and self.vt), "app_id": self.app_id,
                    "owner_open_id": bool(self.owner_open_id), "bot": (self.bot or {}).get("app_name", ""), **self.stats}

    def _err(self, text):
        with self.lock:
            self.stats["errors"] += 1
            self.stats["last_error"], self.stats["last_error_at"] = text, time.time()

    def _post(self, url, payload, token):
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if token:
            headers["Authorization"] = "Bearer " + token
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(url, data, headers, method="POST" if payload is not None else "GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as ex:
            try:
                return json.loads(ex.read())
            except ValueError:
                raise RuntimeError(f"HTTP {ex.code}") from None


def _text(kind, content):
    try:
        c = json.loads(content)
    except ValueError:
        return ""
    if kind == "text":
        return c.get("text", "")
    if kind == "post":                                  # 富文本：把每段文字拼起来
        body = c.get("content") or next((v.get("content") for v in c.values() if isinstance(v, dict)), []) or []
        parts = [c.get("title", "")] + [" ".join(x.get("text", "") for x in line if isinstance(x, dict)) for line in body]
        return "\n".join(p for p in parts if p)
    return f"[{kind} 消息]"
