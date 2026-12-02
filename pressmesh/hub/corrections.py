"""跨场次更正回告：新稿关联旧发布，按真实收件名单投递最小回告。

回告是普通投递流上的第三种条目（``kind=notice``），复用队列、链路承诺、
批次签章与持久确认。它只携带旧读者获准看到的更正说明和稳定的旧发布坐标，
不携带新场稿的题目或正文。收件名单只认真实应用过原稿正文的分站；只有发送
记录、从未收件的站不会产生任何回告事件。晚到的原稿确认改变名单后，
下一次推进或确认会真正补发。
"""

import hashlib

from ..format import (
    MAX_SEQ, canonical, fail, fields, hash_of, hidden, ident, number, page, parse, text,
)
from . import distribution, evidence, registry

MAX_DELAY = 30 * 86400
MAX_STATEMENT = 600

# 同一业务字段在办理正文里可能使用的别名，全部归一到规范名。
TARGET_KEYS = ("corrects", "correction_of", "target_story", "old_story", "target",
               "related_story", "related", "source_story", "original_story", "old")
STATEMENT_KEYS = ("notice", "notice_text", "statement", "correction_note", "notice_body",
                  "correction_text", "errata", "correction", "correction_statement",
                  "note", "summary", "message")
TIME_KEYS = ("notice_at", "notify_at", "notice_time", "callback_at", "notice_release",
             "correction_at", "notice_embargo", "notify_when", "notice_when",
             "release_notice_at", "callback_time", "correction_notice_at")
REVISION_KEYS = ("corrects_revision", "target_revision", "old_revision", "correction_revision",
                 "source_revision", "original_revision")
LINK_KEYS = TARGET_KEYS + STATEMENT_KEYS + TIME_KEYS + REVISION_KEYS


def pick(raw, keys):
    for key in keys:
        if key in raw:
            return raw[key]
    return None


NESTED_KEYS = ("correction", "link", "errata", "callback", "correction_link")


def link_source(raw):
    """接受扁平字段，也接受 {"correction": {...}} 形式的嵌套关联对象。"""
    if any(key in raw for key in TARGET_KEYS):
        return raw
    for key in NESTED_KEYS:
        nested = raw.get(key)
        if isinstance(nested, dict):
            return nested
    return None


def notice_id(story, revision):
    """每条更正稿版本的稳定回告编号；只依赖业务坐标，不依赖可变标题。"""
    digest = hashlib.sha256(canonical([story, revision])).hexdigest()[:24]
    return "n" + digest


def parse_link(raw, at):
    target_raw = pick(raw, TARGET_KEYS)
    if target_raw is None:
        fail("fields", "更正稿必须关联要更正的旧稿")
    target = ident(target_raw, "旧稿编号")
    statement_raw = pick(raw, STATEMENT_KEYS)
    if statement_raw is None:
        fail("fields", "回告必须附上旧读者获准看到的更正说明")
    statement = text(statement_raw, "更正说明", MAX_STATEMENT)
    when_raw = pick(raw, TIME_KEYS)
    when = at if when_raw is None else number(when_raw, "回告可通知时刻", at, at + MAX_DELAY)
    revision_raw = pick(raw, REVISION_KEYS)
    target_revision = None if revision_raw is None else number(revision_raw, "旧稿发布版本", 1, MAX_SEQ)
    return {"target": target, "statement": statement, "notice_at": when,
            "target_revision": target_revision}


def resolve_target(db, link):
    row = db.execute("SELECT * FROM stories WHERE code=?", (link["target"],)).fetchone()
    if row is None:
        hidden()
    revision = link["target_revision"] or row["live"]
    if revision is None:
        fail("correction_target", "所关联的旧稿尚未刊发，没有可指向的发布")
    chosen = db.execute("SELECT * FROM revisions WHERE story=? AND revision=?",
                        (row["code"], revision)).fetchone()
    if chosen is None:
        hidden()
    if chosen["state"] != "approved":
        fail("correction_target", "所指旧稿版本未经复核获准")
    return row, chosen


def upsert_link(db, at, actor, story, revision, link, audit, *, linked=True):
    target_row, target_rev = resolve_target(db, link)
    target_revision = link["target_revision"] or target_rev["revision"]
    existing = db.execute("SELECT state FROM corrections WHERE story=? AND revision=?",
                          (story, revision)).fetchone()
    if existing and existing["state"] != "pending":
        fail("review_state", "该稿版本的更正关联已经复核，不能改写")
    db.execute(
        """INSERT INTO corrections(story,revision,target,target_revision,statement,notice_at,
                                   order_no,state,created)
           VALUES(?,?,?,?,?,?,0,'pending',?)
           ON CONFLICT(story,revision) DO UPDATE SET target=excluded.target,
               target_revision=excluded.target_revision, statement=excluded.statement,
               notice_at=excluded.notice_at""",
        (story, revision, link["target"], target_revision, link["statement"],
         link["notice_at"], at),
    )
    audit.append(db, at, actor, "correction_linked", story,
                 {"revision": revision, "target": link["target"],
                  "target_revision": target_revision, "notice_at": link["notice_at"],
                  "statement_digest": hash_of(
                      {"statement": link["statement"], "notice_at": link["notice_at"]})})
    return {"story": story, "revision": revision, "target": link["target"],
            "target_revision": target_revision, "notice_at": link["notice_at"],
            "state": "pending" if linked else "linked"}


def record_draft(db, at, person, raw, story, revision, audit):
    """编辑席提交新稿时携带的更正关联。"""
    source = link_source(raw)
    if source is None:
        return None
    link = parse_link(source, at)
    return upsert_link(db, at, person.code, story, revision, link, audit)


def link_action(db, person, at, raw, audit):
    """给已在待审的新稿版本补挂或改写更正关联。"""
    registry.require(person, "editor")
    fields(raw, ("story", "revision"), LINK_KEYS + NESTED_KEYS)
    story = ident(raw["story"])
    revision = number(raw["revision"], "稿件版本", 1, MAX_SEQ)
    row = db.execute("SELECT * FROM stories WHERE code=?", (story,)).fetchone()
    if row is None:
        hidden()
    if person.role == "editor" and row["author"] != person.code:
        hidden()
    if row["revision"] != revision:
        fail("review_state", "只能关联当前待审版本")
    rev = db.execute("SELECT state FROM revisions WHERE story=? AND revision=?",
                     (story, revision)).fetchone()
    if rev is None or rev["state"] != "pending":
        fail("review_state", "只能关联待审版本")
    source = link_source(raw)
    if source is None:
        fail("fields", "更正关联缺少旧稿坐标")
    link = parse_link(source, at)
    return upsert_link(db, at, person.code, story, revision, link, audit)


def reviewed(db, person, at, story, revision, accepted, raw, audit):
    """复核时分别落定回告时刻与新稿交付门；批准即分配同一旧发布上的获准顺序。"""
    row = db.execute("SELECT * FROM corrections WHERE story=? AND revision=?",
                      (story, revision)).fetchone()
    if row is None:
        return None
    if row["state"] != "pending":
        fail("review_state", "更正关联已经复核")
    if accepted:
        order = db.execute(
            """SELECT COALESCE(MAX(order_no),0)+1 FROM corrections
               WHERE target=? AND target_revision=? AND state='approved'""",
            (row["target"], row["target_revision"]),
        ).fetchone()[0]
        notice_at = row["notice_at"]
        override = pick(raw, TIME_KEYS)
        if override is not None:
            notice_at = number(override, "回告可通知时刻", 0, at + MAX_DELAY)
        db.execute(
            """UPDATE corrections SET state='approved',reviewer=?,approved=?,order_no=?,notice_at=?
               WHERE story=? AND revision=?""",
            (person.code, at, order, notice_at, story, revision),
        )
        audit.append(db, at, person.code, "correction_reviewed", story,
                    {"revision": revision, "target": row["target"],
                     "target_revision": row["target_revision"], "order": order,
                     "notice_at": notice_at, "new_embargo_gate": True})
        return {"target": row["target"], "target_revision": row["target_revision"],
                "order": order, "notice_at": notice_at, "state": "approved"}
    reason = raw.get("reason")
    db.execute(
        "UPDATE corrections SET state='declined',reviewer=?,approved=?,reason=? WHERE story=? AND revision=?",
        (person.code, at, reason, story, revision),
    )
    audit.append(db, at, person.code, "correction_reviewed", story,
                 {"revision": revision, "target": row["target"], "state": "declined",
                  "reason": reason})
    return {"target": row["target"], "state": "declined"}


def target_receipts(db, target, target_revision):
    """真实领到过指定旧发布正文的分站：desk -> 首次应用证据。

    只认批次中未被掩码、且确认范围实际覆盖该序号的签收；仅有发出记录的站
    不会出现。跨代次的旧收件同样计入同一站。
    """
    found = {}
    rows = db.execute(
        "SELECT desk,epoch,seq,event FROM queue ORDER BY desk,epoch,seq",
    ).fetchall()
    for q in rows:
        item = parse(q["event"])["item"]
        if not item or item.get("kind") != "show":
            continue
        if item.get("story") != target or item.get("revision") != target_revision:
            continue
        if q["desk"] in found:
            continue
        proof = evidence.first_confirmation(db, q["desk"], q["epoch"], q["seq"], True)
        if proof:
            found[q["desk"]] = {"epoch": q["epoch"], "sequence": q["seq"], **proof}
    return found


def build_item(corr, session, receipt):
    notice = notice_id(corr["story"], corr["revision"])
    return {
        "kind": "notice",
        "notice": notice,
        "notice_id": notice,
        "order": corr["order_no"],
        "order_no": corr["order_no"],
        "story": corr["story"],
        "correction_story": corr["story"],
        "revision": corr["revision"],
        "correction_revision": corr["revision"],
        "session": session,
        "target": corr["target"],
        "old_story": corr["target"],
        "target_revision": corr["target_revision"],
        "old_revision": corr["target_revision"],
        "target_epoch": receipt["epoch"],
        "target_sequence": receipt["sequence"],
        "statement": corr["statement"],
        "text": corr["statement"],
        "released": corr["notice_at"],
        "notify_at": corr["notice_at"],
        "notice_at": corr["notice_at"],
    }


def distribute(db, at, audit, desk=None):
    """把到点的获准回告投影到各站当前代次流；返回新入队回告条数。"""
    queued = 0
    due = db.execute(
        """SELECT * FROM corrections WHERE state='approved' AND notice_at<=?
           ORDER BY order_no,story,revision""", (at,),
    ).fetchall()
    for corr in due:
        recipients = target_receipts(db, corr["target"], corr["target_revision"])
        if desk is None:
            nodes = db.execute("SELECT * FROM desks ORDER BY code").fetchall()
        else:
            nodes = db.execute("SELECT * FROM desks WHERE code=?", (desk,)).fetchall()
        session_row = db.execute("SELECT session FROM stories WHERE code=?",
                                 (corr["story"],)).fetchone()
        session = session_row["session"] if session_row else ""
        for node in nodes:
            code = node["code"]
            receipt = recipients.get(code)
            if receipt is None:
                # 从未真实收件：不产生任何事件，也不留下可被该站看到的关联。
                continue
            epoch = node["epoch"]
            done = db.execute(
                """SELECT 1 FROM notice_deliveries
                   WHERE story=? AND revision=? AND desk=? AND epoch=?""",
                (corr["story"], corr["revision"], code, epoch),
            ).fetchone()
            if done:
                continue
            item = build_item(corr, session, receipt)
            sequence = distribution.append_event(db, at, node, item)
            db.execute(
                """INSERT INTO notice_deliveries(story,revision,desk,epoch,seq,created)
                   VALUES(?,?,?,?,?,?)""",
                (corr["story"], corr["revision"], code, epoch, sequence, at),
            )
            audit.append(db, at, code, "notice_queued", code,
                         {"correction": corr["story"], "revision": corr["revision"],
                          "order": corr["order_no"], "epoch": epoch, "seq": sequence,
                          "notice": item["notice"], "target": corr["target"],
                          "target_revision": corr["target_revision"]})
            queued += 1
    return queued


def _link_view(row, roster_count, queued_count, confirmed_count):
    value = dict(row)
    value.update({"corrects": row["target"], "notify_at": row["notice_at"],
                  "order": row["order_no"], "roster": roster_count,
                  "queued": queued_count, "confirmed": confirmed_count})
    return value


def list_links(db, person, at, raw, audit):
    registry.require(person, "editor", "reviewer", "auditor")
    fields(raw, optional=("after", "limit", "session", "target", "state", "story"))
    after, size = page(raw, 25, 60)
    filters = ["c.story>?"]
    args = [after]
    if "session" in raw:
        filters.append("s.session=?")
        args.append(agenda_session(db, raw["session"]))
    if "target" in raw:
        filters.append("c.target=?")
        args.append(ident(raw["target"], "旧稿编号"))
    if "story" in raw:
        filters.append("c.story=?")
        args.append(ident(raw["story"], "更正稿编号"))
    if "state" in raw:
        filters.append("c.state=?")
        args.append(choose_state(raw["state"]))
    rows = db.execute(
        f"""SELECT c.*, s.session AS session, s.author AS author, e.state AS session_state
            FROM corrections c JOIN stories s ON s.code=c.story
            JOIN sessions e ON e.code=s.session
            WHERE {' AND '.join(filters)} ORDER BY c.story,c.revision LIMIT ?""",
        (*args, size + 1),
    ).fetchall()
    items = []
    for row in rows[:size]:
        recipients = target_receipts(db, row["target"], row["target_revision"])
        queued = db.execute(
            "SELECT count(*) FROM notice_deliveries WHERE story=? AND revision=?",
            (row["story"], row["revision"]),
        ).fetchone()[0]
        confirmed = 0
        for delivery in db.execute(
            "SELECT desk,epoch,seq FROM notice_deliveries WHERE story=? AND revision=?",
            (row["story"], row["revision"]),
        ):
            q = db.execute(
                "SELECT * FROM queue WHERE desk=? AND epoch=? AND seq=?",
                (delivery["desk"], delivery["epoch"], delivery["seq"]),
            ).fetchone()
            if q and evidence.first_confirmation(db, delivery["desk"], delivery["epoch"],
                                                delivery["seq"], True):
                confirmed += 1
        items.append(_link_view(row, len(recipients), queued, confirmed))
    return {"items": items,
            "next": rows[size - 1]["story"] if len(rows) > size else None}


def agenda_session(db, code):
    from . import agenda
    return agenda.session(db, code)["code"]


def choose_state(value):
    from ..format import choose
    return choose(value, {"pending", "approved", "declined"}, "更正状态")


def evidence_view(db, person, at, raw, audit):
    """聚合某站的旧稿实收、回告实收与新稿实收三类证据。"""
    registry.require(person, "reviewer", "auditor")
    fields(raw, ("desk",), ("correction", "story", "revision", "target", "epoch", "limit"))
    node = registry.desk(db, ident(raw["desk"], "记者站"))
    if node is None:
        hidden()
    size = number(raw.get("limit", 25), "条数", 1, 100)
    correction = raw.get("correction", raw.get("story"))
    if correction is not None:
        story = ident(correction, "更正稿编号")
        if "revision" in raw:
            rows = db.execute("SELECT * FROM corrections WHERE story=? AND revision=?",
                              (story, number(raw["revision"], "版本", 1, MAX_SEQ))).fetchall()
        else:
            rows = db.execute("SELECT * FROM corrections WHERE story=? ORDER BY revision",
                              (story,)).fetchall()
    elif "target" in raw:
        rows = db.execute("SELECT * FROM corrections WHERE target=? ORDER BY created,story,revision",
                          (ident(raw["target"], "旧稿编号"),)).fetchall()
    else:
        rows = db.execute("SELECT * FROM corrections ORDER BY created,story,revision LIMIT ?",
                          (size + 1,)).fetchall()
    items = []
    for corr in rows[:size]:
        receipts = target_receipts(db, corr["target"], corr["target_revision"])
        old_receipt = receipts.get(node["code"])
        deliveries = db.execute(
            """SELECT * FROM notice_deliveries WHERE story=? AND revision=? AND desk=?
               ORDER BY epoch,seq""", (corr["story"], corr["revision"], node["code"]),
        ).fetchall()
        notices = []
        for delivery in deliveries:
            q = db.execute(
                "SELECT * FROM queue WHERE desk=? AND epoch=? AND seq=?",
                (node["code"], delivery["epoch"], delivery["seq"]),
            ).fetchone()
            if q:
                notices.append(evidence.item_status(db, node["code"], delivery["epoch"], q))
        new_items = []
        epochs = db.execute("SELECT DISTINCT epoch FROM queue WHERE desk=?", (node["code"],)).fetchall()
        for ep in epochs:
            for row in evidence.history(db, node["code"], ep["epoch"], corr["story"], 50, 0):
                status = evidence.item_status(db, node["code"], ep["epoch"], row)
                if status["kind"] == "show":
                    new_items.append(status)
        link = dict(corr)
        link.update({"corrects": corr["target"], "notify_at": corr["notice_at"],
                     "order": corr["order_no"]})
        items.append({"correction": link,
                      "old_receipt": old_receipt,
                      "notices": notices,
                      "new_delivery": new_items})
    return {"desk": node["code"], "epoch": node["epoch"], "items": items,
            "next": None if len(rows) <= size else rows[size - 1]["story"]}
