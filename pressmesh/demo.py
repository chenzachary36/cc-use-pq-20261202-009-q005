"""演示流动采访站的延迟时序与中心确认链。"""

from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import time

from .edge.reader import Edge
from .format import Problem, encode_key
from .hub.console import Hub
from .hub.registry import make
from .storage import EDGE, HUB, Store


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


class Session:
    def __init__(self, folder, now):
        self.clock, self.folder = Clock(now), Path(folder)
        storage = Store(self.folder / "dispatch.sqlite", HUB)
        storage.initialise()
        self.hub = Hub(storage, secrets.token_bytes(32), self.clock)
        self.people = {}
        for role in ("editor", "reviewer", "auditor"):
            material = secrets.token_bytes(32)
            self.people[role] = material
            self.hub.manage("add-actor", {"actor": role, "role": role, "material": encode_key(material)})

    def add(self, code, audience):
        material = encode_key(secrets.token_bytes(32))
        self.hub.manage("add-desk", {"desk": code, "label": code, "audience": audience, "material": material})
        store = Store(self.folder / (code + ".sqlite"), EDGE)
        store.initialise()
        return Edge(store, {"desk": code, "material": material, "epoch": 1}, self.clock)

    def ask(self, role, action, body, request=None):
        envelope = make(self.people[role], role, self.clock.now, action, request or ("req-" + secrets.token_hex(12)), body)
        return self.hub.operation(envelope)

    def draft(self, code, content, audiences, embargo, base=None):
        value = {"story": code, "session": "field-visit", "title": "走访合成简报",
                 "body": content, "audiences": audiences, "embargo": embargo}
        if base:
            value["base"] = base
        self.ask("editor", "draft", value)
        return self.ask("reviewer", "review", {"story": code, "revision": (base or 0) + 1, "accept": True})

    def setup(self, *nodes):
        self.ask("editor", "create-session", {"session": "field-visit", "title": "合成交流场次"})
        for edge in nodes:
            self.ask("reviewer", "subscribe", {"desk": edge.code, "session": "field-visit",
                                             "starts": self.clock.now, "ends": self.clock.now + 900})

    def pull(self, edge, limit=18):
        value = self.hub.send(edge.request(limit))
        ack = edge.apply(value)
        return value, self.hub.confirm(ack)


def assertion(value, message):
    if not value:
        raise RuntimeError(message)


def scenario(flow, media, guests):
    start = flow.clock.now
    flow.setup(media, guests)
    flow.draft("field-note", "原定采访集合地点", ["press", "guests"], start + 10)
    waiting, _ = flow.pull(media)
    assertion(waiting["value"]["frames"] == [] and media.list({})["items"] == [], "解禁前出现了简报")
    flow.clock.now += 11
    flow.pull(media)
    assertion(media.read({"story": "field-note"})["revision"] == 1, "首次投递未保存")
    flow.draft("field-note", "记者站更正集合地点", ["press"], flow.clock.now, 1)
    outdated, _ = flow.pull(guests)
    assertion(all(row["item"] is None or row["item"]["kind"] == "hide" for row in outdated["value"]["frames"]),
              "延迟收件仍取得了无权材料")
    sent, acked = flow.pull(media)
    assertion(acked["advanced"] and media.read({"story": "field-note"})["revision"] == 2, "更正未取得实收")
    flow.ask("reviewer", "retract", {"story": "field-note", "reason": "合成场次取消"})
    flow.pull(media)
    report = flow.hub.check()
    assertion(report["ok"] and media.check()["ok"] and guests.check()["ok"], "中继账本未通过核验")
    try:
        media.read({"story": "field-note"})
    except Problem as error:
        assertion(error.code == "not_visible", "撤回失败")
    else:
        raise RuntimeError("已撤回简报仍在可读架")
    return {"embargo_held": True, "corrected_revision": 2, "guest_redacted": True,
            "withdrawn": True, "through": sent["value"]["through"], "counts": report["counts"]}


def demo():
    with TemporaryDirectory(prefix="pressmesh-demo-") as name:
        flow = Session(name, int(time.time()))
        return scenario(flow, flow.add("media-room", "press"), flow.add("guest-room", "guests"))


def correction_scenario(flow, press, guests, silent):
    """跨场次更正回告的合成时序：双时间门、真实名单、晚到确认与顺序规则。"""
    start = flow.clock.now
    flow.setup(press, guests)
    flow.ask("reviewer", "subscribe", {"desk": silent.code, "session": "field-visit",
                                     "starts": start, "ends": start + 900})
    flow.draft("background-note", "上一场的背景稿：集合地点以旧版为准。", ["press", "guests"], start)
    flow.pull(press)
    flow.pull(guests)
    # silent 只有中心发送记录，本机从未收件。
    flow.hub.send(silent.request())
    # 首场结束，press/guests 退订并同步隐藏；silent 仍未领取。
    flow.ask("reviewer", "unsubscribe", {"desk": press.code, "session": "field-visit",
                                         "reason": "首场采访结束"})
    flow.ask("reviewer", "unsubscribe", {"desk": guests.code, "session": "field-visit",
                                        "reason": "首场采访结束"})
    flow.pull(press)
    flow.pull(guests)
    # 下一场跟进同一事件：新稿禁发时刻更晚，回告时刻更早。
    flow.ask("editor", "create-session", {"session": "follow-up", "title": "跟进采访场次"})
    flow.ask("reviewer", "subscribe", {"desk": press.code, "session": "follow-up",
                                     "starts": start, "ends": start + 1800})
    draft = {"story": "follow-up-note", "session": "follow-up",
             "title": "跟进稿：更正后的集合安排（禁发）", "body": "新场稿正文，暂不向旧读者发送。",
             "audiences": ["press"], "embargo": start + 600,
             "corrects": "background-note",
             "notice": "更正说明：背景稿中的集合地点作废，改以记者站后续通知为准。",
             "notice_at": start + 30}
    flow.ask("editor", "draft", draft)
    reviewed = flow.ask("reviewer", "review",
                        {"story": "follow-up-note", "revision": 1, "accept": True})
    flow.clock.now = start + 31
    notice_packet, _ = flow.pull(press)
    guest_notice, _ = flow.pull(guests)
    # 第二次勘误指向同一旧发布，获准顺序更靠后且先到。
    flow.clock.now = start + 60
    flow.ask("editor", "draft", {"story": "follow-up-correction", "session": "follow-up",
                                 "title": "第二次跟进稿", "body": "第二次新场正文。",
                                 "audiences": ["press"], "embargo": start + 900,
                                 "corrects": "background-note",
                                 "notice": "第二次说明：集合地点最终改为东门三层。",
                                 "notice_at": start + 60})
    flow.ask("reviewer", "review",
             {"story": "follow-up-correction", "revision": 1, "accept": True})
    second, _ = flow.pull(press)
    press_notes = press.notices({})
    evidence = flow.ask("auditor", "correction-evidence",
                        {"desk": press.code, "correction": "follow-up-note"})["items"][0]
    silent_evidence = flow.ask("auditor", "correction-evidence",
                               {"desk": silent.code, "correction": "follow-up-note"})["items"][0]
    return {"review_order": reviewed["correction"]["order"],
            "first_notice_frames": sum(1 for f in notice_packet["value"]["frames"]
                                       if f["item"] and f["item"]["kind"] == "notice"),
            "guest_notice_frames": sum(1 for f in guest_notice["value"]["frames"]
                                       if f["item"] and f["item"]["kind"] == "notice"),
            "second_notice_frames": sum(1 for f in second["value"]["frames"]
                                        if f["item"] and f["item"]["kind"] == "notice"),
            "press_marks": press_notes["marks"],
            "press_notice_count": press_notes["count"],
            "old_receipt_evidence": bool(evidence["old_receipt"]),
            "notice_receipt_evidence": bool(evidence["notices"][0]["confirmed_payload"]),
            "silent_roster": silent_evidence["old_receipt"],
            "silent_notices": len(silent_evidence["notices"]),
            "hub_ok": flow.hub.check()["ok"], "press_ok": press.check()["ok"],
            "guest_ok": guests.check()["ok"]}


def correction_demo():
    with TemporaryDirectory(prefix="pressmesh-correction-") as name:
        flow = Session(name, int(time.time()))
        press = flow.add("press-room", "press")
        guests = flow.add("guest-room", "guests")
        silent = flow.add("silent-room", "press")
        return correction_scenario(flow, press, guests, silent)
