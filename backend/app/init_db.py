import sqlite3
from sqlalchemy import text
from .database import engine, SessionLocal, Base, DB_PATH

# Seed tag data: (name, category, subgroup)
SEED_TAGS = [
    # meal_type
    ("Breakfast", "meal_type", None),
    ("Brunch", "meal_type", None),
    ("Lunch", "meal_type", None),
    ("Dinner", "meal_type", None),
    ("Snack", "meal_type", None),
    ("Cocktails", "meal_type", None),
    # cooking_style - food prep
    ("Oven", "cooking_style", None),
    ("Stovetop", "cooking_style", None),
    ("Grill", "cooking_style", None),
    ("Barbecue/Smoker", "cooking_style", None),
    ("Deep Fryer", "cooking_style", None),
    ("Pressure Cooker", "cooking_style", None),
    ("Griddle", "cooking_style", None),
    # cooking_style - cocktail prep (subgroup so UI can render as a separate subtab)
    ("Shaken", "cooking_style", "cocktail"),
    ("Stirred", "cooking_style", "cocktail"),
    ("Built", "cooking_style", "cocktail"),
    ("Blended", "cooking_style", "cocktail"),
    # main_ingredient
    ("Chicken", "main_ingredient", None),
    ("Pork", "main_ingredient", None),
    ("Beef", "main_ingredient", None),
    ("Fish", "main_ingredient", None),
    ("Seafood", "main_ingredient", None),      # apart from Fish since 0280
    ("Vegetarian", "main_ingredient", None),
    ("Game", "main_ingredient", None),
]

BUILTIN_GROUPS = [
    ("meal_type", "Meal Type"),
    ("cooking_style", "Cooking Style"),
    ("main_ingredient", "Main Ingredient"),
    ("custom", "Custom"),   # always last; tags typed in the edit screen land here
]

NEW_RECIPE_COLUMNS = {
    "tags_text": "TEXT DEFAULT ''",
    "content_text": "TEXT DEFAULT ''",
    "favorite": "INTEGER NOT NULL DEFAULT 0",
    "tastiness_rating": "INTEGER",
    "cook_time_rating": "TEXT",
    "difficulty_rating": "TEXT",
    "actual_cook_time_minutes": "INTEGER",
    "notes": "TEXT",
    "autotag_ignored": "INTEGER NOT NULL DEFAULT 0",
    # Existing recipes aren't flagged: they were saved before the flag existed.
    "needs_review": "INTEGER NOT NULL DEFAULT 0",
    # Recently deleted (0109): none deleted before it existed.
    "deleted_at": "DATETIME",
    # Language (0125): empty means guessed from the text.
    "language": "TEXT",
}

FTS_COLUMNS = ("title", "raw_text", "tags_text", "content_text", "notes")
_COLS = ", ".join(FTS_COLUMNS)
_NEW = ", ".join("new." + c for c in FTS_COLUMNS)
_OLD = ", ".join("old." + c for c in FTS_COLUMNS)
FTS_CREATE_SQL = f"CREATE VIRTUAL TABLE IF NOT EXISTS recipes_fts USING fts5({_COLS}, content='recipes', content_rowid='id')"
FTS_VOCAB_SQL = "CREATE VIRTUAL TABLE IF NOT EXISTS recipes_fts_vocab USING fts5vocab('recipes_fts', 'row')"
# Per column (0312): search's typo vocabulary leaves the original text out.
FTS_VOCAB_COL_SQL = "CREATE VIRTUAL TABLE IF NOT EXISTS recipes_fts_vocab_col USING fts5vocab('recipes_fts', 'col')"

# The index holds live recipes only (0119): one in Recently deleted leaves
# it and comes back on Put back. Otherwise its words were still offered as
# typo corrections, and it still counted in ranking. A trigger can't branch,
# so each statement carries the condition as INSERT ... SELECT ... WHERE.
# PRAGMA integrity_check and FTS5's own integrity-check pass; only
# integrity-check with rank 1, which compares against every row of the
# recipes table, reports the binned ones as missing.
_LIVE_MARK = "-- live recipes only (0119)"
FTS_TRIGGER_SQL = [
    f"""
    CREATE TRIGGER IF NOT EXISTS recipes_ai AFTER INSERT ON recipes BEGIN {_LIVE_MARK}
        INSERT INTO recipes_fts(rowid, {_COLS}) SELECT new.id, {_NEW} WHERE new.deleted_at IS NULL;
    END;
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS recipes_ad AFTER DELETE ON recipes BEGIN {_LIVE_MARK}
        INSERT INTO recipes_fts(recipes_fts, rowid, {_COLS})
            SELECT 'delete', old.id, {_OLD} WHERE old.deleted_at IS NULL;
    END;
    """,
    f"""
    CREATE TRIGGER IF NOT EXISTS recipes_au AFTER UPDATE ON recipes BEGIN {_LIVE_MARK}
        INSERT INTO recipes_fts(recipes_fts, rowid, {_COLS})
            SELECT 'delete', old.id, {_OLD} WHERE old.deleted_at IS NULL;
        INSERT INTO recipes_fts(rowid, {_COLS}) SELECT new.id, {_NEW} WHERE new.deleted_at IS NULL;
    END;
    """,
]


def _rebuild_fts(cur):
    """Refill the index from the recipes table, then take out the ones in
    Recently deleted ('rebuild' reads every row of the content table)."""
    cur.execute("INSERT INTO recipes_fts(recipes_fts) VALUES('rebuild')")
    cur.execute(f"INSERT INTO recipes_fts(recipes_fts, rowid, {_COLS}) "
                f"SELECT 'delete', id, {_COLS} FROM recipes WHERE deleted_at IS NOT NULL")


# recipes.content_text = all ingredient lines and step texts, in order.
_CONTENT_SQL = """
    COALESCE((SELECT group_concat(raw_line, ' ') FROM (SELECT raw_line FROM ingredients
              WHERE recipe_id = {rid} ORDER BY position)), '')
    || ' ' ||
    COALESCE((SELECT group_concat(text, ' ') FROM (SELECT text FROM steps
              WHERE recipe_id = {rid} ORDER BY position)), '')
"""
CONTENT_TRIGGER_SQL = []
for _table in ("ingredients", "steps"):
    for _event, _ref in (("INSERT", "new"), ("UPDATE", "new"), ("DELETE", "old")):
        CONTENT_TRIGGER_SQL.append(f"""
        CREATE TRIGGER IF NOT EXISTS {_table}_content_{_event.lower()} AFTER {_event} ON {_table} BEGIN
            UPDATE recipes SET content_text = {_CONTENT_SQL.format(rid=_ref + ".recipe_id")}
            WHERE id = {_ref}.recipe_id;
        END;
        """)


# The columns every recipe save, edit, delete and load looks rows up by.
# Without them each content trigger above read the whole ingredients and
# steps tables: saving one recipe took 104 ms at 4,000 recipes (21 ms at
# 260), and emptying 1,000 from Recently deleted held the write lock for
# 6 s (Claude review of 0138). recipe_tags' key starts with recipe_id, so
# only tag_id needs its own.
INDEX_SQL = [
    "CREATE INDEX IF NOT EXISTS ix_ingredients_recipe_id ON ingredients (recipe_id)",
    "CREATE INDEX IF NOT EXISTS ix_steps_recipe_id ON steps (recipe_id)",
    "CREATE INDEX IF NOT EXISTS ix_recipe_tags_tag_id ON recipe_tags (tag_id)",
]

# Feeds (0256): a feed item added as a recipe goes back to "seen" when that
# recipe is deleted for good (Recently deleted emptied or purged, or any
# other delete), in one place rather than in each path that deletes. While
# the recipe waits in Recently deleted its row is still there, so the item
# stays "added". A dismissed one stays dismissed, only losing its recipe
# (added items can be dismissed: owner, 2026-12-04). After create_all(),
# which makes feed_items; made again at each start (DROP first), so a
# changed body replaces the old one.
FEED_TRIGGER_SQL = [
    "DROP TRIGGER IF EXISTS recipes_feed_item_release",
    """
    CREATE TRIGGER recipes_feed_item_release AFTER DELETE ON recipes BEGIN
        UPDATE feed_items SET state = CASE WHEN state IN ('dismissed', 'cleared') THEN state ELSE 'seen' END,
                              recipe_id = NULL
        WHERE recipe_id = old.id;
    END;
    """,
]


def _migrate_and_setup_schema():
    """
    Runs entirely on a single, isolated sqlite3 connection (not the
    SQLAlchemy pooled engine, and not concurrent with any ORM Session).
    Dropping/recreating an FTS5 virtual table from one connection while
    another connection holds an open session against the same file is what
    corrupts the SQLite file in practice -- this keeps all DDL + backfill
    in one connection, fully committed and closed, before the app's normal
    pooled engine or any ORM session touches the database at all.
    """
    conn = sqlite3.connect(DB_PATH)
    try:
        cur = conn.cursor()

        existing_cols = {row[1] for row in cur.execute("PRAGMA table_info(recipes)")}
        table_exists = bool(existing_cols)

        email_cols = {row[1] for row in cur.execute("PRAGMA table_info(email_ingest_settings)")}
        if email_cols and "allowed_senders" not in email_cols:
            cur.execute("ALTER TABLE email_ingest_settings ADD COLUMN allowed_senders TEXT NOT NULL DEFAULT ''")
        if email_cols and "last_problem" not in email_cols:
            cur.execute("ALTER TABLE email_ingest_settings ADD COLUMN last_problem TEXT")
        if email_cols and "last_problem_at" not in email_cols:
            cur.execute("ALTER TABLE email_ingest_settings ADD COLUMN last_problem_at DATETIME")
        if email_cols and "language" not in email_cols:
            cur.execute("ALTER TABLE email_ingest_settings ADD COLUMN language VARCHAR NOT NULL DEFAULT 'en'")
        if email_cols and "recent_recipients" not in email_cols:
            cur.execute("ALTER TABLE email_ingest_settings ADD COLUMN recent_recipients TEXT NOT NULL DEFAULT '[]'")
        if email_cols and "batch_subject_keyword" not in email_cols:
            cur.execute("ALTER TABLE email_ingest_settings ADD COLUMN batch_subject_keyword VARCHAR NOT NULL DEFAULT '[RECIPES]'")

        queue_cols = {row[1] for row in cur.execute("PRAGMA table_info(email_notification_queue)")}
        if queue_cols and "note" not in queue_cols:
            cur.execute("ALTER TABLE email_notification_queue ADD COLUMN note BOOLEAN NOT NULL DEFAULT 0")

        tag_cols = {row[1] for row in cur.execute("PRAGMA table_info(tags)")}
        for col, decl in (("keywords", "TEXT NOT NULL DEFAULT ''"),
                          ("rules_out_vegetarian", "INTEGER NOT NULL DEFAULT 0"),
                          ("user_defined", "INTEGER NOT NULL DEFAULT 0")):
            if tag_cols and col not in tag_cols:
                cur.execute(f"ALTER TABLE tags ADD COLUMN {col} {decl}")

        # Automatic backups (0101): the last one that worked, from round 13.
        # Filled in from the last attempt when that one worked.
        backup_cols = {row[1] for row in cur.execute("PRAGMA table_info(backup_schedule)")}
        if backup_cols and "last_success_at" not in backup_cols:
            cur.execute("ALTER TABLE backup_schedule ADD COLUMN last_success_at DATETIME")
            cur.execute("UPDATE backup_schedule SET last_success_at = last_run_at WHERE last_ok = 1")

        # Feeds (0256): when the feed last listed an item (review-0258).
        feed_cols = {row[1] for row in cur.execute("PRAGMA table_info(feeds)")}
        if feed_cols and "final_url" not in feed_cols:
            cur.execute("ALTER TABLE feeds ADD COLUMN final_url VARCHAR")
        # Keyword rules (0275).
        # Rules switched off (0308).
        for col, decl in (("rules", "TEXT NOT NULL DEFAULT '[]'"), ("last_ruled", "INTEGER NOT NULL DEFAULT 0"),
                          ("rules_off", "TEXT NOT NULL DEFAULT '[]'")):
            if feed_cols and col not in feed_cols:
                cur.execute(f"ALTER TABLE feeds ADD COLUMN {col} {decl}")
        # Staples switched off (0310).
        staples_cols = {row[1] for row in cur.execute("PRAGMA table_info(staples)")}
        if staples_cols and "off" not in staples_cols:
            cur.execute("ALTER TABLE staples ADD COLUMN off TEXT NOT NULL DEFAULT '[]'")
        settings_cols = {row[1] for row in cur.execute("PRAGMA table_info(feed_settings)")}
        if settings_cols and "rules_off" not in settings_cols:
            cur.execute("ALTER TABLE feed_settings ADD COLUMN rules_off TEXT NOT NULL DEFAULT '[]'")
        feed_item_cols = {row[1] for row in cur.execute("PRAGMA table_info(feed_items)")}
        if feed_item_cols and "listed_at" not in feed_item_cols:
            cur.execute("ALTER TABLE feed_items ADD COLUMN listed_at DATETIME")
        if feed_item_cols and "dismissed_by" not in feed_item_cols:
            cur.execute("ALTER TABLE feed_items ADD COLUMN dismissed_by TEXT")
        # Readable posts (0303).
        for col, decl in (("readable", "BOOLEAN"), ("unreadable_reason", "TEXT"), ("checked_at", "DATETIME")):
            if feed_item_cols and col not in feed_item_cols:
                cur.execute(f"ALTER TABLE feed_items ADD COLUMN {col} {decl}")

        if table_exists:
            for col, decl in NEW_RECIPE_COLUMNS.items():
                if col not in existing_cols:
                    cur.execute(f"ALTER TABLE recipes ADD COLUMN {col} {decl}")

            fts_cols = set()
            try:
                fts_cols = {row[1] for row in cur.execute("PRAGMA table_info(recipes_fts)")}
            except sqlite3.OperationalError:
                pass

            if fts_cols and set(FTS_COLUMNS) - fts_cols:
                # DO NOT REORDER THE STATEMENTS IN THIS BLOCK.
                # The index is missing a column (older version). Order
                # matters: drop the index and its triggers FIRST, then
                # backfill, then rebuild. Backfilling with the triggers in
                # place makes each UPDATE ask the index to delete entries it
                # never contained, which corrupts an external-content FTS5
                # table ("database disk image is malformed") -- caught by
                # migrating a real old-format database before release.
                cur.execute("DROP TRIGGER IF EXISTS recipes_ai")
                cur.execute("DROP TRIGGER IF EXISTS recipes_ad")
                cur.execute("DROP TRIGGER IF EXISTS recipes_au")
                cur.execute("DROP TABLE IF EXISTS recipes_fts")
                if "tags_text" not in fts_cols:
                    cur.execute("""
                        UPDATE recipes
                        SET tags_text = COALESCE((
                            SELECT group_concat(t.name, ' ')
                            FROM recipe_tags rt JOIN tags t ON t.id = rt.tag_id
                            WHERE rt.recipe_id = recipes.id
                        ), '')
                    """)
                cur.execute(f"UPDATE recipes SET content_text = {_CONTENT_SQL.format(rid='recipes.id')}")
                cur.execute(FTS_CREATE_SQL)
                _rebuild_fts(cur)
                for stmt in FTS_TRIGGER_SQL:
                    cur.execute(stmt)
            elif not fts_cols:
                # recipes table exists but recipes_fts doesn't (shouldn't
                # normally happen, but handle it defensively)
                cur.execute(FTS_CREATE_SQL)
                for stmt in FTS_TRIGGER_SQL:
                    cur.execute(stmt)
                _rebuild_fts(cur)

            else:
                # Triggers from before 0119 index recipes in Recently deleted
                # too: replace them, and take the binned ones out.
                current = [r[0] or "" for r in cur.execute(
                    "SELECT sql FROM sqlite_master WHERE type = 'trigger' "
                    "AND name IN ('recipes_ai', 'recipes_ad', 'recipes_au')")]
                if current and not all(_LIVE_MARK in sql for sql in current):
                    for name in ("recipes_ai", "recipes_ad", "recipes_au"):
                        cur.execute(f"DROP TRIGGER IF EXISTS {name}")
                    _rebuild_fts(cur)
                    for stmt in FTS_TRIGGER_SQL:
                        cur.execute(stmt)

            for stmt in CONTENT_TRIGGER_SQL:
                cur.execute(stmt)

        conn.commit()
    finally:
        conn.close()


def init_db():
    # 1. Create any missing tables (fresh install) via the ORM.
    Base.metadata.create_all(bind=engine)
    engine.dispose()  # ensure no pooled connection is held open before raw migration

    # 2. Column/FTS migration for existing databases, in total isolation.
    _migrate_and_setup_schema()

    # 3. Fresh-install case: recipes_fts + triggers won't exist yet after
    # step 1 (create_all doesn't know about virtual tables). Create them now
    # if still missing -- harmless no-op if the migration step above already
    # handled it.
    with engine.connect() as conn:
        conn.execute(text(FTS_CREATE_SQL))
        # The index's own word list, for search's typo tolerance (search.py).
        conn.execute(text(FTS_VOCAB_SQL))
        conn.execute(text(FTS_VOCAB_COL_SQL))
        for stmt in FTS_TRIGGER_SQL + CONTENT_TRIGGER_SQL:
            conn.execute(text(stmt))
        for stmt in INDEX_SQL:
            conn.execute(text(stmt))
        for stmt in FEED_TRIGGER_SQL:
            conn.execute(text(stmt))
        # A restored backup's "settings blanked" mark: it describes that
        # file, not this library (backup.REDACTED_MARK_TABLE).
        conn.execute(text("DROP TABLE IF EXISTS backup_settings_blanked"))
        # Recipes added from a page with no yield before that was fixed in
        # url_ingest hold the text "None" as their servings.
        conn.execute(text("UPDATE recipes SET servings = NULL WHERE servings = 'None'"))
        # A cook time of 0 is no cook time: the page showed "0 min" and the
        # export nothing. Not stored as 0 any more (main._logged_minutes).
        conn.execute(text("UPDATE recipes SET actual_cook_time_minutes = NULL WHERE actual_cook_time_minutes = 0"))
        conn.commit()

    # 4. Seed tag data.
    from . import models
    db = SessionLocal()
    try:
        new_seafood = db.query(models.Tag).filter_by(name="Seafood", category="main_ingredient").first() is None
        for name, category, subgroup in SEED_TAGS:
            existing = db.query(models.Tag).filter_by(name=name, category=category).first()
            if not existing:
                db.add(models.Tag(name=name, category=category, subgroup=subgroup))
        db.flush()
        _merge_other_seafood(db, models)
        if new_seafood:
            # Once, when Seafood first exists (a database from before 0280,
            # or a backup of one restored): Fish recipes the tagger now calls
            # Seafood get it, and lose Fish if it finds no fish (owner).
            _split_fish_from_seafood(db, models)
        # Vegetarian never beside a meat or fish tag (owner, 0280): the
        # session's rule (models._vegetarian_rule) keeps it so from now on;
        # recipes saved with both before lose Vegetarian.
        _drop_vegetarian_beside_meat(db, models)
        # A tag whose group row is gone (deleted outside the app, or a restored
        # database) would vanish from the sidebar while still on recipes:
        # move it to Custom. (DeepSeek review.)
        known = {g.key for g in db.query(models.TagGroup).all()} | {k for k, _ in BUILTIN_GROUPS}
        for tag in db.query(models.Tag).filter(models.Tag.category.notin_(known)).all():
            clash = db.query(models.Tag).filter_by(name=tag.name, category="custom").first()
            if clash:
                for r in list(tag.recipes):
                    if clash not in r.tags:
                        r.tags.append(clash)
                db.delete(tag)
            else:
                tag.category = "custom"
        for pos, (key, label) in enumerate(BUILTIN_GROUPS):
            if not db.get(models.TagGroup, key):
                db.add(models.TagGroup(key=key, label=label, builtin=True,
                                           position=1000 if key == "custom" else pos))
        # Typed tags no recipe has, left from before they went with their
        # last recipe (tag_cleanup, owner 2026-11-28).
        from .tag_cleanup import drop_all_unused_tags
        drop_all_unused_tags(db)
        db.commit()
    finally:
        db.close()


def _split_fish_from_seafood(db, models):
    from .ingestion.tagger import keyword_suggestions
    fish = db.query(models.Tag).filter_by(name="Fish", category="main_ingredient").first()
    seafood = db.query(models.Tag).filter_by(name="Seafood", category="main_ingredient").first()
    if fish is None or seafood is None:
        return
    moved = added = 0
    for r in list(fish.recipes):
        found = {n for n, c, _ in keyword_suggestions(
            r.title, [i.name or i.raw_line for i in r.ingredients], " ".join(s.text for s in r.steps))
            if c == "main_ingredient"}
        if "Seafood" not in found:
            continue
        if seafood not in r.tags:
            r.tags.append(seafood)
        if "Fish" in found:
            added += 1
        else:
            r.tags.remove(fish)
            moved += 1
        r.tags_text = " ".join(t.name for t in r.tags)
    if moved or added:
        from .logging_setup import get_logger
        get_logger("tags").info("Tags: Seafood apart from Fish: %d recipe(s) moved to Seafood, "
                                      "%d given Seafood beside Fish", moved, added)


def drop_vegetarian_beside_meat(db, models) -> int:
    """Also run when a tag is marked "rules out Vegetarian" (review-0280
    #5). Returns how many recipes lost Vegetarian; the caller commits."""
    return _drop_vegetarian_beside_meat(db, models)


def _drop_vegetarian_beside_meat(db, models):
    from .ingestion.tagger import MEAT_FISH_TAGS
    veg = db.query(models.Tag).filter_by(name="Vegetarian", category="main_ingredient").first()
    if veg is None:
        return
    meat = {t.id for t in db.query(models.Tag).filter(
        (models.Tag.category == "main_ingredient") & models.Tag.name.in_(MEAT_FISH_TAGS)
        | models.Tag.rules_out_vegetarian.is_(True))} - {veg.id}
    dropped = 0
    for r in list(veg.recipes):
        if any(t.id in meat for t in r.tags):
            r.tags.remove(veg)
            r.tags_text = " ".join(t.name for t in r.tags)
            dropped += 1
    if dropped:
        from .logging_setup import get_logger
        get_logger("tags").info("Tags: Vegetarian removed from %d recipe(s) that also have a meat or fish tag",
                                      dropped)
    return dropped

def _merge_other_seafood(db, models):
    """A Seafood tag of the owner's own in another group (review-0280 #3:
    the owner's library had one in Custom, and the tag tree then listed two):
    its recipes take the built-in one, and it goes. At each start, so a
    database where 0280 already made the second one is mended too."""
    from sqlalchemy import func
    seafood = db.query(models.Tag).filter_by(name="Seafood", category="main_ingredient").first()
    if seafood is None:
        return
    for other in db.query(models.Tag).filter(func.lower(models.Tag.name) == "seafood", models.Tag.id != seafood.id).all():
        for r in list(other.recipes):
            if seafood not in r.tags:
                r.tags.append(seafood)
            r.tags.remove(other)
            r.tags_text = " ".join(t.name for t in r.tags)
        db.delete(other)
        from .logging_setup import get_logger
        get_logger("tags").info("Tags: your own Seafood tag (%s) merged into the built-in one", other.category)
