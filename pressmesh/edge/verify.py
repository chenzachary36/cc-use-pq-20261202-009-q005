"""由本机保存的签章投递批次重建已显示的简报与读期。"""

from .. import packet
from ..format import ZERO, Problem, hash_of, parse
from . import shelf


def confirmed_packet(row, code, epoch, key):
    raw, ack = parse(row["dispatched"]), parse(row["result"])
    batch = packet.batch(key, raw, row["packet_at"])
    signed = packet.ack_value(key, ack)
    expected = (code, epoch, row["through"], row["checksum"], batch["head"])
    if (signed["desk"], signed["epoch"], signed["through"], signed["packet"], signed["head"]) != expected:
        raise ValueError("确认不匹配")
    if ((batch["desk"], batch["epoch"], batch["through"], hash_of(raw)) != expected[:4]
            or not batch["from_seq"] <= signed["applied_from"] <= batch["through"]
            or not batch["at"] - packet.SKEW <= signed["at"] < batch["until"]):
        raise ValueError("批次不匹配")
    return batch, signed


def replay(db, code, epoch, key):
    issues = []
    signatures = {}
    batches = db.execute("SELECT * FROM packet_receipts ORDER BY rowid").fetchall()
    high, serial, latest, lease = 0, 0, 0, 0
    checksum = ZERO
    for row in batches:
        try:
            batch, receipt = confirmed_packet(row, code, epoch, key)
            if batch["serial"] <= serial or batch["at"] < latest or receipt["applied_from"] != high:
                raise ValueError("水位或确认时刻变化")
            for frame in batch["frames"]:
                index = frame["link"]["sequence"]
                if index <= high:
                    if hash_of(frame["link"]) != hash_of(signatures[index]["link"]):
                        raise ValueError("重叠片段冲突")
                else:
                    signatures[index] = frame
            high, serial, latest = batch["through"], batch["serial"], batch["at"]
            checksum = row["checksum"]
            lease = batch["until"] if high == batch["tip"] else 0
        except (Problem, TypeError, ValueError, KeyError):
            issues.append({"reason": "receipt", "through": row["through"]})
    return signatures, (high, serial, latest, lease, checksum), issues


def inspect(db, config):
    code, epoch, key = packet.credential(config)
    node = shelf.endpoint(db)
    structural = db.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok"
    from_delivery, timeline, issues = replay(db, code, epoch, key)
    parent, last, expected = ZERO, 0, {}
    for row in db.execute("SELECT * FROM seen ORDER BY seq"):
        try:
            frame = parse(row["item"])
            digest = packet.frame(frame)
            if (row["seq"] != last + 1 or frame["link"]["previous"] != parent
                    or digest != row["digest"] or from_delivery.get(row["seq"]) != frame):
                issues.append({"seq": row["seq"], "reason": "chain"})
            value = frame["item"]
            if value is not None:
                if value["kind"] == "hide":
                    expected.pop(value["story"], None)
                elif value["kind"] == "notice":
                    # 回告不进稿件架投影，其依据由 notices/notice_marks 单独核验。
                    pass
                else:
                    expected[value["story"]] = {k: v for k, v in value.items() if k != "kind"} | {"event": row["seq"]}
        except (Problem, TypeError, KeyError):
            issues.append({"seq": row["seq"], "reason": "payload"})
        parent, last = row["digest"], row["seq"]
    if node:
        if (node["code"], node["epoch"], node["high"], node["head"]) != (code, epoch, last, parent):
            issues.append({"reason": "head"})
        if tuple(node[k] for k in ("high", "serial", "refreshed", "read_until", "last_packet")) != timeline:
            issues.append({"reason": "lease"})
    elif last or from_delivery:
        issues.append({"reason": "head"})
    current = {row["story"]: dict(row) for row in db.execute("SELECT * FROM shelf")}
    if current != expected:
        issues.append({"reason": "projection"})
    notice_rows = db.execute("SELECT * FROM notices").fetchall()
    for notice in notice_rows:
        frame_row = db.execute("SELECT item FROM seen WHERE digest=?", (notice["proof"],)).fetchone()
        if frame_row is not None:
            try:
                payload = parse(frame_row["item"])["item"]
                if (payload.get("kind") != "notice" or payload.get("notice") != notice["notice"]
                        or payload.get("order") != notice["ord"]
                        or payload.get("statement") != notice["statement"]
                        or payload.get("target") != notice["target_story"]
                        or payload.get("target_revision") != notice["target_revision"]):
                    issues.append({"notice": notice["notice"], "reason": "notice_payload"})
            except (Problem, TypeError, KeyError):
                issues.append({"notice": notice["notice"], "reason": "notice_payload"})
    for mark in db.execute("SELECT * FROM notice_marks"):
        winner = db.execute(
            """SELECT notice,ord FROM notices WHERE target_story=? AND target_revision=?
               ORDER BY ord DESC,rowid ASC LIMIT 1""",
            (mark["target_story"], mark["target_revision"]),
        ).fetchone()
        if winner is None or winner["notice"] != mark["winner_notice"] or winner["ord"] != mark["winner_order"]:
            issues.append({"target": mark["target_story"], "revision": mark["target_revision"],
                           "reason": "notice_mark"})
    return {"ok": structural and not issues, "sqlite": structural, "through": last, "issues": issues[:80],
            "stories": len(current), "notices": len(notice_rows),
            "marks": db.execute("SELECT count(*) FROM notice_marks").fetchone()[0]}
