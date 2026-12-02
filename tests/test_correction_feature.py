"""跨场次更正回告（correction notices）的行为核验。

覆盖任务说明中的每条边界：双时间门、真实收件名单、发送记录站隔离、
回告早于新稿、边缘过时标记与其他资料可用、晚到确认补发、多场次更正
同一发布的顺序规则、密钥代次隔离，以及三类实收证据。
"""

from contextlib import contextmanager
from threading import Thread

from pressmesh.format import encode_key, hash_of
from pressmesh.edge.reader import Edge
from pressmesh.edge.sync import catch_up
from pressmesh.transport import Client, Relay

from support import RelayCase


def correction_draft(**changes):
    value = {
        "story": "follow-note", "session": "follow-up",
        "title": "跟进场新稿标题", "body": "跟进场新稿正文（禁发）",
        "audiences": ["press"], "embargo": 5_000_000,
        "corrects": "background", "notice": "更正说明：旧稿地点有误。",
        "notice_at": 4_000_000,
    }
    value.update(changes)
    return value


class CorrectionTests(RelayCase):
    def start_followup(self, sessions=("follow-up",)):
        for session in sessions:
            self.flow.ask("editor", "create-session",
                          {"session": session, "title": "跟进场次-" + session})

    def test_cross_session_notice_dual_gates_marking_and_other_materials(self):
        self.flow.setup(self.press, self.guests)
        self.hold = self.flow.add("hold-room", "press")
        self.subscribe(endpoint=self.hold)
        self.silent = self.flow.add("silent-room", "press")
        self.subscribe(endpoint=self.silent)
        base = self.start

        self.put("background", "旧背景稿正文", audience=("press", "guests"))
        self.flow.pull(self.press)
        self.flow.pull(self.guests)
        self.flow.pull(self.hold)
        # 只有发送记录、从未收件的站：中心做出了完整投递件，但本机从不应用。
        send_only = self.flow.hub.send(self.silent.request())
        self.assertEqual(send_only["value"]["frames"][0]["item"]["story"], "background")
        self.assertEqual(self.silent.status()["state"], "uninitialised")

        # 记者站在首场结束时退订（press/guests），并同步到隐藏；hold 仍持有旧架。
        self.flow.ask("reviewer", "unsubscribe",
                      {"desk": self.press.code, "session": "field-visit", "reason": "采访结束退订"})
        self.flow.ask("reviewer", "unsubscribe",
                      {"desk": self.guests.code, "session": "field-visit", "reason": "采访结束退订"})
        self.flow.pull(self.press)
        self.flow.pull(self.guests)

        self.start_followup()
        self.flow.ask("reviewer", "subscribe",
                      {"desk": self.press.code, "session": "follow-up",
                       "starts": base, "ends": base + 900})

        notice_at = base + 60
        new_embargo = base + 300
        draft = correction_draft(embargo=new_embargo, notice_at=notice_at,
                                 notice="更正：集合地点应为东门三层，旧稿地址作废。")
        submitted = self.flow.ask("editor", "draft", draft)
        self.assertEqual(submitted["state"], "pending")
        self.assertEqual(submitted["correction"]["target"], "background")
        self.assertEqual(submitted["correction"]["target_revision"], 1)
        reviewed = self.flow.ask("reviewer", "review",
                                 {"story": "follow-note", "revision": 1, "accept": True})
        self.assertEqual(reviewed["state"], "approved")
        self.assertEqual(reviewed["correction"]["order"], 1)
        self.assertEqual(reviewed["correction"]["notice_at"], notice_at)

        # 通知时刻未到：任何站都拿不到回告；新稿禁发期也不得投递。
        self.clock.now = base + 30
        waiting, _ = self.flow.pull(self.press)
        self.assertEqual([f["item"]["kind"] if f["item"] else None
                          for f in waiting["value"]["frames"]], [])
        with self.error("not_visible"):
            self.read("follow-note")

        # 到通知时刻：退订后的 press 与 guests 仍收到最小回告。
        self.clock.now = notice_at
        packet, acked = self.flow.pull(self.press)
        notice_frames = [f for f in packet["value"]["frames"]
                         if f["item"] is not None and f["item"]["kind"] == "notice"]
        self.assertEqual(len(notice_frames), 1)
        item = notice_frames[0]["item"]
        self.assertEqual(item["target"], "background")
        self.assertEqual(item["target_revision"], 1)
        self.assertEqual(item["order"], 1)
        self.assertEqual(item["statement"], "更正：集合地点应为东门三层，旧稿地址作废。")
        self.assertEqual(item["released"], notice_at)
        self.assertNotIn("body", item)
        self.assertNotIn("title", item)
        self.assertTrue(acked["advanced"])

        guest_packet, _ = self.flow.pull(self.guests)
        guest_notices = [f["item"] for f in guest_packet["value"]["frames"]
                         if f["item"] is not None and f["item"]["kind"] == "notice"]
        self.assertEqual(len(guest_notices), 1)
        self.assertEqual(guest_notices[0]["statement"], item["statement"])

        hold_packet, _ = self.flow.pull(self.hold)
        self.assertTrue(any(f["item"] and f["item"]["kind"] == "notice"
                            for f in hold_packet["value"]["frames"]))

        notes = self.press.notices({})
        self.assertEqual(notes["count"], 1)
        self.assertTrue(notes["items"][0]["winner"])
        self.assertEqual(notes["marks"][0]["target"], "background")
        self.assertEqual(notes["marks"][0]["revision"], 1)
        self.assertEqual(notes["marks"][0]["notice"], item["notice"])

        # press 已随退订同步隐藏旧稿：普通查阅旧稿不再开放，但回告台账可指认过时发布。
        with self.error("not_visible"):
            self.read("background")

        # hold 的旧稿仍在架：普通 read 直接标出过时与获准说明，正文仍可查。
        old_view = self.read("background", edge=self.hold)
        self.assertEqual(old_view["body"], "旧背景稿正文")
        self.assertTrue(old_view["outdated"])
        self.assertEqual(old_view["notice_statement"], item["statement"])

        # 其他当前获准资料不受回告影响，仍可正常投递与查阅。
        other = {"story": "other-live", "session": "follow-up", "title": "在场其他简报",
                 "body": "其他资料正文", "audiences": ["press"], "embargo": self.clock.now}
        self.flow.ask("editor", "draft", other)
        self.flow.ask("reviewer", "review",
                      {"story": "other-live", "revision": 1, "accept": True})
        self.flow.pull(self.press)
        self.assertEqual(self.read("other-live")["body"], "其他资料正文")

        # 全局推进一次：只有发送记录的 silent 仍不在名单，永远没有回告事件。
        self.flow.hub.refresh()
        silent_evidence = self.flow.ask(
            "auditor", "correction-evidence",
            {"desk": self.silent.code, "correction": "follow-note"})["items"][0]
        self.assertIsNone(silent_evidence["old_receipt"])
        self.assertEqual(silent_evidence["notices"], [])
        self.assertEqual(self.flow.ask("auditor", "desk-delivery",
                                       {"desk": self.silent.code, "story": "follow-note"})["items"], [])
        silent_notes = self.silent.notices({})
        self.assertEqual(silent_notes["count"], 0)

        # 新稿正式刊发时刻到达后，新场授权受众才拿到题目与正文。
        self.clock.now = new_embargo + 1
        new_packet, _ = self.flow.pull(self.press)
        shows = [f["item"] for f in new_packet["value"]["frames"]
                 if f["item"] is not None and f["item"]["kind"] == "show"]
        self.assertEqual(len(shows), 1)
        self.assertEqual(shows[0]["story"], "follow-note")
        self.assertEqual(shows[0]["title"], draft["title"])
        self.assertEqual(self.read("follow-note")["body"], draft["body"])
        with self.error("not_visible"):
            self.read("follow-note", edge=self.guests)

        # 三类实收证据各自可查。
        old_evidence = self.desk_evidence("background")["items"]
        old_show = next(row for row in old_evidence if row["kind"] == "show")
        self.assertIsNotNone(old_show["confirmed_payload"])
        new_evidence = self.flow.ask("auditor", "desk-delivery",
                                     {"desk": self.press.code, "story": "follow-note"})["items"]
        kinds = {row["kind"]: row for row in new_evidence}
        self.assertIsNotNone(kinds["notice"]["confirmed_payload"])
        self.assertIsNotNone(kinds["show"]["confirmed_payload"])
        aggregated = self.flow.ask("auditor", "correction-evidence",
                                   {"desk": self.press.code, "correction": "follow-note"})["items"][0]
        self.assertIsNotNone(aggregated["old_receipt"])
        self.assertIsNotNone(aggregated["notices"][0]["confirmed_payload"])
        self.assertTrue(any(row["kind"] == "show" and row["confirmed_payload"]
                           for row in aggregated["new_delivery"]))

        self.assertTrue(self.flow.hub.check()["ok"])
        self.assertTrue(self.press.check()["ok"])
        self.assertTrue(self.guests.check()["ok"])
        self.assertTrue(self.hold.check()["ok"])

    def test_late_durable_old_receipt_expands_roster_and_triggers_resend(self):
        self.flow.setup(self.press, self.guests)
        base = self.start
        self.put("late-bg", "晚确认的旧稿", audience=("press", "guests"))
        # press 的原稿批次已落盘并生成持久回执，但回执尚未补交中心。
        old_packet = self.flow.hub.send(self.press.request())
        late_ack = self.press.apply(old_packet)
        self.assertEqual(self.press.status()["high"], 1)
        # guests 正常完成实收确认，构成最初的旧读者名单。
        self.flow.pull(self.guests)

        self.start_followup()
        self.flow.ask("editor", "draft", correction_draft(
            story="late-fix", corrects="late-bg", notice="补发更正说明。",
            notice_at=base, embargo=base + 500))
        self.flow.ask("reviewer", "review",
                      {"story": "late-fix", "revision": 1, "accept": True})
        # 到点投递：名单里只有 guests。
        guest_packet, _ = self.flow.pull(self.guests)
        self.assertTrue(any(f["item"] and f["item"]["kind"] == "notice"
                            for f in guest_packet["value"]["frames"]))
        self.assertEqual(self.press.notices({})["count"], 0)

        # 晚到的原稿持久确认到达中心：名单扩大，中心在同一确认路径真正补发。
        confirmed = self.flow.hub.confirm(late_ack)
        self.assertTrue(confirmed["advanced"])
        resent = self.flow.hub.send(self.press.request())
        resent_notices = [f["item"] for f in resent["value"]["frames"]
                          if f["item"] is not None and f["item"]["kind"] == "notice"]
        self.assertEqual(len(resent_notices), 1)
        self.assertEqual(resent_notices[0]["target"], "late-bg")
        receipt = self.press.apply(resent)
        self.flow.hub.confirm(receipt)
        notes = self.press.notices({})
        self.assertEqual(notes["count"], 1)
        self.assertEqual(notes["marks"][0]["winner_notice"], resent_notices[0]["notice"])

        evidence = self.flow.ask("auditor", "correction-evidence",
                                 {"desk": self.press.code, "correction": "late-fix"})["items"][0]
        self.assertIsNotNone(evidence["old_receipt"])
        self.assertIsNotNone(evidence["notices"][0]["confirmed_payload"])
        self.assertTrue(self.flow.hub.check()["ok"])
        self.assertTrue(self.press.check()["ok"])

    def test_late_ack_via_socket_catchup_also_resends_notice(self):
        self.flow.setup(self.press)
        self.put("socket-bg", "套接字晚确认旧稿")
        with self.actual_relay() as client:
            offered = client.wire("dispatch", self.press.request(1))
            receipt = self.press.apply(offered)
            self.assertEqual(self.press.diagnose({})["unreported"]["remaining"], 1)
            # 此时不补交确认，直接离开中继。
        self.start_followup()
        self.flow.ask("editor", "draft", correction_draft(
            story="socket-fix", corrects="socket-bg", notice="中继补发说明。",
            notice_at=self.clock.now, embargo=self.clock.now + 500))
        self.flow.ask("reviewer", "review",
                      {"story": "socket-fix", "revision": 1, "accept": True})
        with self.actual_relay() as client:
            outcome = catch_up(self.press, client, 6, 3)
        self.assertTrue(outcome["caught_up"])
        notes = self.press.notices({})
        self.assertEqual(notes["count"], 1)
        self.assertTrue(self.flow.hub.check()["ok"])
        self.assertTrue(self.press.check()["ok"])

    def test_two_sessions_correct_same_publication_latest_approved_wins(self):
        self.flow.setup(self.press)
        base = self.start
        self.put("shared-bg", "同一份旧背景稿")
        self.flow.pull(self.press)

        self.start_followup(("session-a", "session-b"))
        # 第一次勘误（获准顺序 1），通知时刻排得很晚。
        self.flow.ask("editor", "draft", correction_draft(
            story="correction-a", session="session-a",
            title="甲场更正题", body="甲场新稿正文",
            corrects="shared-bg", notice="第一次说明：地点为甲。",
            notice_at=base + 100, embargo=base + 500))
        review_a = self.flow.ask("reviewer", "review",
                                 {"story": "correction-a", "revision": 1, "accept": True})
        self.assertEqual(review_a["correction"]["order"], 1)

        # 第二次勘误（获准顺序 2），通知先到。
        self.clock.now = base + 10
        self.flow.ask("editor", "draft", correction_draft(
            story="correction-b", session="session-b",
            title="乙场更正题", body="乙场新稿正文",
            corrects="shared-bg", notice="第二次说明：地点改为乙。",
            notice_at=base + 20, embargo=base + 500))
        review_b = self.flow.ask("reviewer", "review",
                                 {"story": "correction-b", "revision": 1, "accept": True})
        self.assertEqual(review_b["correction"]["order"], 2)

        self.clock.now = base + 20
        b_packet, _ = self.flow.pull(self.press)
        b_item = next(f["item"] for f in b_packet["value"]["frames"]
                      if f["item"] and f["item"]["kind"] == "notice")
        self.assertEqual(b_item["order"], 2)
        b_id = b_item["notice"]
        view = self.read("shared-bg")
        self.assertTrue(view["outdated"])
        self.assertEqual(view["notice_statement"], "第二次说明：地点改为乙。")

        # 最早的说明迟到：在更晚的时刻才随链路到达，不得覆盖后来获准的说明。
        self.clock.now = base + 100
        a_packet, _ = self.flow.pull(self.press)
        a_item = next(f["item"] for f in a_packet["value"]["frames"]
                      if f["item"] and f["item"]["kind"] == "notice")
        self.assertEqual(a_item["order"], 1)
        a_id = a_item["notice"]

        notes = self.press.notices({"target": "shared-bg"})
        self.assertEqual({item["notice"] for item in notes["items"]}, {a_id, b_id})
        mark = notes["marks"][0]
        self.assertEqual(mark["winner_notice"], b_id)
        self.assertEqual(mark["winner_order"], 2)
        winners = {item["notice"]: item["winner"] for item in notes["items"]}
        self.assertTrue(winners[b_id])
        self.assertFalse(winners[a_id])
        view = self.read("shared-bg")
        self.assertEqual(view["notice"], b_id)
        self.assertEqual(view["notice_statement"], "第二次说明：地点改为乙。")

        listed = self.flow.ask("reviewer", "corrections", {"target": "shared-bg", "limit": 10})
        orders = sorted(item["order_no"] for item in listed["items"])
        self.assertEqual(orders, [1, 2])
        self.assertTrue(self.flow.hub.check()["ok"])
        self.assertTrue(self.press.check()["ok"])

    def test_key_reregistration_attributes_notice_to_same_desk_and_epoch_watermark(self):
        self.flow.setup(self.press)
        base = self.start
        self.put("rotate-bg", "换密钥前的旧稿")
        old_packet, _ = self.flow.pull(self.press)
        self.start_followup()
        self.flow.ask("editor", "draft", correction_draft(
            story="rot-fix", corrects="rotate-bg", notice="换代次后的回告。",
            notice_at=base, embargo=base + 500))
        self.flow.ask("reviewer", "review",
                      {"story": "rot-fix", "revision": 1, "accept": True})
        notice_packet, _ = self.flow.pull(self.press)
        notice_item = next(f["item"] for f in notice_packet["value"]["frames"]
                           if f["item"] and f["item"]["kind"] == "notice")
        old_ack = self.press.resume_ack(hash_of(notice_packet))
        self.assertEqual(self.channel(epoch=1)["ack"], 2)

        replacement = encode_key(bytes(range(32)))
        rotated = self.flow.hub.manage("rotate-desk",
                                      {"desk": self.press.code, "material": replacement})
        self.assertEqual(rotated["epoch"], 2)
        new_edge = Edge(self.press.store,
                        {"desk": self.press.code, "material": replacement, "epoch": 2},
                        self.clock)
        replay, receipt = self.flow.pull(new_edge)
        self.assertEqual(replay["value"]["from_seq"], 0)
        self.assertEqual(receipt["epoch"], 2)
        kinds = [f["item"]["kind"] if f["item"] else None for f in replay["value"]["frames"]]
        self.assertIn("show", kinds)
        self.assertIn("notice", kinds)
        self.assertEqual(new_edge.notices({})["count"], 1)
        self.assertEqual(self.channel(epoch=2)["ack"], replay["value"]["through"])

        # 旧代次回包不能通过当前密钥核对，也不能改变当前投递水位。
        with self.error("packet_proof"):
            self.flow.hub.confirm(old_ack)
        self.assertEqual(self.channel(epoch=2)["ack"], 2)
        self.assertEqual(self.channel(epoch=1)["ack"], 2)

        evidence = self.flow.ask("auditor", "correction-evidence",
                                {"desk": self.press.code, "correction": "rot-fix"})["items"][0]
        self.assertIsNotNone(evidence["old_receipt"])
        self.assertEqual(len(evidence["notices"]), 2)
        self.assertTrue(all(n["confirmed_payload"] for n in evidence["notices"]))
        self.assertTrue(new_edge.check()["ok"])
        self.assertTrue(self.flow.hub.check()["ok"])

    def test_declined_and_missing_target_create_no_notice(self):
        self.flow.setup(self.press)
        self.start_followup()
        base = self.start
        with self.error("not_visible"):
            self.flow.ask("editor", "draft", correction_draft(
                story="ghost-fix", corrects="does-not-exist",
                embargo=base + 100, notice_at=base + 50))
        self.put("real-bg", "真实旧稿")
        self.flow.pull(self.press)
        self.flow.ask("editor", "draft", correction_draft(
            story="declined-fix", corrects="real-bg",
            notice_at=self.clock.now, embargo=self.clock.now + 100))
        self.flow.ask("reviewer", "review", {"story": "declined-fix", "revision": 1,
                                             "accept": False, "reason": "关联依据不足"})
        packet, _ = self.flow.pull(self.press)
        self.assertFalse(any(f["item"] and f["item"]["kind"] == "notice"
                             for f in packet["value"]["frames"]))
        listed = self.flow.ask("reviewer", "corrections", {"target": "real-bg"})
        self.assertEqual(listed["items"][0]["state"], "declined")
        self.assertEqual(self.press.notices({})["count"], 0)
        self.assertTrue(self.flow.hub.check()["ok"])
        self.assertTrue(self.press.check()["ok"])

    @contextmanager
    def actual_relay(self):
        path = self.directory / "correction-hub.sock"
        with Relay(path, self.flow.hub) as server:
            serving = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
            serving.start()
            try:
                yield Client(path)
            finally:
                server.shutdown()
                serving.join(timeout=3)
                self.assertFalse(serving.is_alive())

    def test_correction_rides_courier_exchange_and_accepts_api_aliases(self):
        from pressmesh import courier
        self.flow.setup(self.press)
        base = self.start
        self.put("courier-bg", "交接目录里的旧稿")
        shared = self.directory / "courier-corr"
        shared.mkdir(mode=0o700)
        courier.edge_prepare(self.press, shared, "old-drop", 5)
        courier.hub_dispatch(self.flow.hub, shared, "old-drop")
        courier.edge_accept(self.press, shared, "old-drop")
        self.assertTrue(courier.hub_accept(self.flow.hub, shared, "old-drop")["advanced"])
        self.assertEqual(self.read("courier-bg")["body"], "交接目录里的旧稿")

        self.start_followup()
        self.flow.ask("editor", "draft", {
            "story": "nested-fix", "session": "follow-up", "title": "嵌套关联题",
            "body": "嵌套正文", "audiences": ["press"], "embargo": base + 999,
            "correction": {"corrects": "courier-bg", "notice": "嵌套里的说明", "notice_at": base}})
        # 补挂动作的别名与扁平字段归一。
        self.flow.ask("editor", "associate-correction", {
            "story": "nested-fix", "revision": 1, "corrects": "courier-bg",
            "notice": "交接回告说明（确认版）", "notice_at": base})
        self.flow.ask("reviewer", "review",
                      {"story": "nested-fix", "revision": 1, "accept": True})

        courier.edge_prepare(self.press, shared, "notice-drop", 5)
        courier.hub_dispatch(self.flow.hub, shared, "notice-drop")
        accepted = courier.edge_accept(self.press, shared, "notice-drop")
        self.assertEqual(accepted["through"], 2)
        self.assertTrue(courier.hub_accept(self.flow.hub, shared, "notice-drop")["advanced"])

        notes = self.press.correction_notices({"target": "courier-bg"})
        self.assertEqual(notes["count"], 1)
        self.assertIn("确认版", notes["items"][0]["statement"])
        self.assertEqual(self.press.notice_list({})["marks"][0]["target"], "courier-bg")
        self.assertEqual(self.press.status()["outdated_marks"], 1)
        evidence = self.flow.ask("auditor", "notice-evidence",
                                {"desk": self.press.code, "story": "nested-fix"})["items"][0]
        self.assertIsNotNone(evidence["old_receipt"])
        self.assertIsNotNone(evidence["notices"][0]["confirmed_payload"])
        self.assertTrue(self.flow.hub.check()["ok"])
        self.assertTrue(self.press.check()["ok"])
