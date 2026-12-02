"""记者站本机回告依据留存与原稿过时标记。

每条回告按稳定编号保存为“说明依据”，永不按到达顺序覆盖。同一旧发布
（story + revision，而非可变标题）的标记取所有已收到依据中获准顺序
``order`` 最大的一条；晚到的最早勘误不会覆盖后来获准的说明。
"""

from ..format import fields, ident, number


def apply_notice(db, at, item, seq, proof):
    db.execute(
        """INSERT INTO notices(notice,correction_story,correction_revision,ord,target_story,
               target_revision,statement,released,seq,proof,received)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(notice) DO UPDATE SET seq=excluded.seq, proof=excluded.proof""",
        (item["notice"], item["story"], item["revision"], item["order"], item["target"],
         item["target_revision"], item["statement"], item["released"], seq, proof, at),
    )
    mark_winner(db, item["target"], item["target_revision"], at)


def mark_winner(db, target_story, target_revision, at):
    """以最新获准且已拿到的说明标记原稿。"""
    winner = db.execute(
        """SELECT notice,ord FROM notices
           WHERE target_story=? AND target_revision=? ORDER BY ord DESC,rowid ASC LIMIT 1""",
        (target_story, target_revision),
    ).fetchone()
    if winner is None:
        return
    db.execute(
        """INSERT INTO notice_marks(target_story,target_revision,winner_notice,winner_order,updated)
           VALUES(?,?,?,?,?)
           ON CONFLICT(target_story,target_revision) DO UPDATE SET
             winner_notice=excluded.winner_notice, winner_order=excluded.winner_order,
             updated=excluded.updated""",
        (target_story, target_revision, winner["notice"], winner["ord"], at),
    )


def mark_for(db, story, revision):
    return db.execute(
        "SELECT winner_notice,winner_order FROM notice_marks WHERE target_story=? AND target_revision=?",
        (story, revision),
    ).fetchone()


def statement_for(db, notice):
    row = db.execute("SELECT statement FROM notices WHERE notice=?", (notice,)).fetchone()
    return row["statement"] if row else None


def get_notice(db, notice):
    row = db.execute("SELECT * FROM notices WHERE notice=?", (notice,)).fetchone()
    if row is None:
        return None
    value = dict(row)
    value.update({"kind": "notice", "id": row["notice"], "notice_id": row["notice"],
                  "order": row["ord"], "order_no": row["ord"],
                  "target": row["target_story"], "target_revision": row["target_revision"],
                  "story": row["correction_story"], "revision": row["correction_revision"],
                  "text": row["statement"], "at": row["released"]})
    return value


def listing(db, raw):
    fields(raw, optional=("target", "target_revision", "story", "limit"))
    size = number(raw.get("limit", 50), "回告条数", 1, 200)
    where, args = [], []
    if "target" in raw:
        where.append("target_story=?")
        args.append(ident(raw["target"], "旧稿编号"))
    if "story" in raw:
        where.append("correction_story=?")
        args.append(ident(raw["story"], "更正稿编号"))
    if "target_revision" in raw:
        where.append("target_revision=?")
        args.append(number(raw["target_revision"], "旧发布版本", 1))
    clause = (" WHERE " + " AND ".join(where)) if where else ""
    rows = db.execute(
        f"SELECT * FROM notices{clause} ORDER BY rowid DESC LIMIT ?", (*args, size),
    ).fetchall()
    items = []
    for row in rows:
        value = dict(row)
        mark = mark_for(db, row["target_story"], row["target_revision"])
        value.update({"kind": "notice", "id": row["notice"], "notice_id": row["notice"],
                      "order": row["ord"], "order_no": row["ord"],
                      "target": row["target_story"],
                      "target_revision": row["target_revision"],
                      "story": row["correction_story"],
                      "revision": row["correction_revision"],
                      "text": row["statement"], "at": row["released"],
                      "winner": bool(mark is not None and mark["winner_notice"] == row["notice"])})
        items.append(value)
    marks = []
    for row in db.execute("SELECT * FROM notice_marks ORDER BY target_story,target_revision"):
        mark = dict(row)
        mark.update({"target": row["target_story"], "revision": row["target_revision"],
                     "notice": row["winner_notice"], "order": row["winner_order"]})
        marks.append(mark)
    return {"items": items, "marks": marks, "count": len(items)}
