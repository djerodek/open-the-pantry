from sqlalchemy import (
    Column, Integer, String, Text, ForeignKey, DateTime, Table, UniqueConstraint, Float, Boolean, Index, text
)
from sqlalchemy import event
from sqlalchemy.orm import Session, relationship, with_loader_criteria
from sqlalchemy.sql import func
from .database import Base

recipe_tags = Table(
    "recipe_tags",
    Base.metadata,
    Column("recipe_id", Integer, ForeignKey("recipes.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Integer, ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
)


class Recipe(Base):
    __tablename__ = "recipes"

    id = Column(Integer, primary_key=True)
    title = Column(String, nullable=False)
    source_url = Column(String, nullable=True)
    # 'url' | 'pdf' | 'document' | 'screenshot' | 'manual' | 'email' | 'feed' | 'import'
    source_type = Column(String, nullable=False)
    servings = Column(String, nullable=True)
    prep_time = Column(String, nullable=True)
    cook_time = Column(String, nullable=True)
    total_time = Column(String, nullable=True)
    image_path = Column(String, nullable=True)
    raw_text = Column(Text, nullable=True)
    notes = Column(Text, nullable=True)  # free-form user notes, separate from any source content
    # Denormalized, space-joined tag names -- kept in sync by the app whenever
    # tags are set (see main.py). Lets FTS5 search match on tags without
    # complex triggers across the many-to-many recipe_tags table.
    tags_text = Column(Text, nullable=True, default="")
    # Ingredients and steps as one searchable text column. Maintained by
    # SQLite triggers on the ingredients/steps tables (see init_db), so every
    # write path keeps it current -- search used to cover only the title and
    # raw_text, which manual recipes don't have and edits never update.
    content_text = Column(Text, nullable=True, default="")
    # Average OCR word confidence (0-100), NULL if not OCR-derived
    ocr_confidence = Column(Float, nullable=True)

    favorite = Column(Boolean, nullable=False, default=False)
    # Left out of Settings -> Tags -> "Add suggested tags" (the per-recipe
    # Suggest tags button in the edit form still works).
    autotag_ignored = Column(Boolean, nullable=False, default=False)
    # Saved without anyone checking it (batch links, batch PDFs, email):
    # shown as "To review" and left out of learning until it is saved from
    # Edit or marked "Looks right" (review.py).
    needs_review = Column(Boolean, nullable=False, default=False)
    # Set when the recipe is deleted (UTC): it waits in Recently deleted for
    # RECENTLY_DELETED_DAYS, then the sweep deletes it for good. Every ORM
    # query leaves such recipes out (see _hide_recently_deleted below).
    deleted_at = Column(DateTime, nullable=True)
    tastiness_rating = Column(Integer, nullable=True)  # 1-5
    cook_time_rating = Column(String, nullable=True)  # 'quick' | 'moderate' | 'long'
    difficulty_rating = Column(String, nullable=True)  # 'easy' | 'medium' | 'hard'
    # 'en' | 'fr' set by hand in Edit recipe; empty means "guess from the
    # text" (app/language.py). Read by What to eat?'s Language filter.
    language = Column(String, nullable=True)
    # Real-world time the user logged actually making it (distinct from any
    # prep/cook/total time pulled from a source). Stored as total minutes for
    # simple bucket filtering; dd:hh:mm is a display/input concern only.
    actual_cook_time_minutes = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())

    ingredients = relationship(
        "Ingredient", back_populates="recipe", order_by="Ingredient.position",
        cascade="all, delete-orphan"
    )
    steps = relationship(
        "Step", back_populates="recipe", order_by="Step.position",
        cascade="all, delete-orphan"
    )
    tags = relationship("Tag", secondary=recipe_tags, back_populates="recipes")
    # The files a photo, document or email import was read from (owner,
    # 2026-12-17; originals.py).
    originals = relationship(
        "RecipeFile", back_populates="recipe", order_by="RecipeFile.position",
        cascade="all, delete-orphan"
    )

    @property
    def actual_cook_time(self):
        from .time_utils import minutes_to_ddhhmm
        return minutes_to_ddhhmm(self.actual_cook_time_minutes)

    @property
    def detected_language(self):
        """The language guessed from the title, ingredients and steps, as
        loaded (content_text can lag the rows until the session commits)."""
        from .language import guess_language
        return guess_language(" ".join([self.title or "", *(i.raw_line or "" for i in self.ingredients),
                                        *(s.text or "" for s in self.steps)]))


class Ingredient(Base):
    __tablename__ = "ingredients"

    id = Column(Integer, primary_key=True)
    recipe_id = Column(Integer, ForeignKey("recipes.id", ondelete="CASCADE"))
    position = Column(Integer, default=0)
    raw_line = Column(Text, nullable=False)
    quantity = Column(String, nullable=True)
    unit = Column(String, nullable=True)
    name = Column(String, nullable=True)

    recipe = relationship("Recipe", back_populates="ingredients")


class Step(Base):
    __tablename__ = "steps"

    id = Column(Integer, primary_key=True)
    recipe_id = Column(Integer, ForeignKey("recipes.id", ondelete="CASCADE"))
    position = Column(Integer, default=0)
    text = Column(Text, nullable=False)

    recipe = relationship("Recipe", back_populates="steps")


class RecipeFile(Base):
    """A file a recipe was read from, kept in uploads/ (originals.py): every
    photo of a photo import, a PDF, Word or text file, an email's
    attachment. Two rows can name one file (Duplicate); it's removed with
    the last. AUTOINCREMENT: an id is never given to another file, as a
    browser may still hold the old one under it (review-0329 #5)."""
    __tablename__ = "recipe_files"
    __table_args__ = ({"sqlite_autoincrement": True},)

    id = Column(Integer, primary_key=True)
    recipe_id = Column(Integer, ForeignKey("recipes.id", ondelete="CASCADE"), index=True)
    position = Column(Integer, default=0)
    filename = Column(String, nullable=False, index=True)   # "orig-<hex>.<ext>" in uploads/
    kind = Column(String, nullable=False)                    # 'image' | 'pdf' | 'docx' | 'text'
    name = Column(String, nullable=True)                     # as it was called when imported, for showing
    size = Column(Integer, nullable=False, default=0)

    recipe = relationship("Recipe", back_populates="originals")


class Tag(Base):
    __tablename__ = "tags"
    __table_args__ = (UniqueConstraint("name", "category", name="uq_tag_name_category"),)

    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    # 'meal_type' | 'cooking_style' | 'main_ingredient' | 'custom'
    category = Column(String, nullable=False)
    # e.g. 'cocktail' for shaken/stirred/built/blended under cooking_style; NULL otherwise
    subgroup = Column(String, nullable=True)
    # Extra words the tagger looks for, comma-separated, on top of its
    # built-in list (tagger.KEYWORD_MAP). Set from Settings -> Tag groups.
    keywords = Column(Text, nullable=False, default="")
    # Main-ingredient tags only: a match means the recipe isn't Vegetarian.
    rules_out_vegetarian = Column(Boolean, nullable=False, default=False)
    # Added in Settings (can be deleted there); built-in and recipe-created
    # tags can't.
    user_defined = Column(Boolean, nullable=False, default=False)

    recipes = relationship("Recipe", secondary=recipe_tags, back_populates="tags")


class TagGroup(Base):
    """A tag category: the three built in (meal_type, cooking_style,
    main_ingredient), "custom", and any added in Settings. Tag.category
    holds the key."""
    __tablename__ = "tag_groups"

    key = Column(String, primary_key=True)
    label = Column(String, nullable=False)
    position = Column(Integer, nullable=False, default=100)
    builtin = Column(Boolean, nullable=False, default=False)


class EmailIngestSettings(Base):
    """Singleton row (always id=1) holding the optional email-ingest
    feature's configuration. One account/login is used for both IMAP
    (reading) and SMTP (sending) -- covers the common case of using one
    email account for both; a dedicated inbox/alias for this feature is
    recommended (see README) rather than a primary personal account."""
    __tablename__ = "email_ingest_settings"

    id = Column(Integer, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)

    imap_host = Column(String, nullable=True)
    imap_port = Column(Integer, nullable=False, default=993)
    # WARNING: the two TLS flags mean different things (legacy column
    # names; see email_client.py). imap_use_ssl=True is implicit TLS;
    # smtp_use_tls=True is STARTTLS and False is implicit TLS. The port
    # decides in practice (email_client.smtp_uses_implicit_tls).
    imap_use_ssl = Column(Boolean, nullable=False, default=True)

    smtp_host = Column(String, nullable=True)
    smtp_port = Column(Integer, nullable=False, default=587)
    smtp_use_tls = Column(Boolean, nullable=False, default=True)   # inverted sense: see the warning above

    username = Column(String, nullable=True)
    # Fernet-encrypted (see crypto.py) -- never stored or returned as plaintext.
    password_encrypted = Column(Text, nullable=True)

    notify_email = Column(String, nullable=True)  # where success/failure notifications are sent
    subject_keyword = Column(String, nullable=False, default="[RECIPE]")
    # A subject with this one is a batch: every link in it is saved as a
    # recipe of its own (routes.email._scan_batch_email; owner, 2026-11-25).
    # A default in the table too: a row written without it (settings kept
    # through a restore by an older version, routes.backup._put_back_rows)
    # still goes in.
    batch_subject_keyword = Column(String, nullable=False, default="[RECIPES]", server_default="[RECIPES]")
    # Comma-separated addresses ("me@example.com") and/or domains
    # ("@example.com"). Empty = accept any sender, as before.
    allowed_senders = Column(Text, nullable=False, default="")
    daily_scan_hour = Column(Integer, nullable=False, default=3)  # 0-23, container-local time
    cooldown_minutes = Column(Integer, nullable=False, default=30)

    last_notification_sent_at = Column(DateTime(timezone=True), nullable=True)
    last_scan_at = Column(DateTime(timezone=True), nullable=True)
    # What went wrong on the latest scan that couldn't finish its job
    # (couldn't read the inbox, or the result email didn't go out), shown in
    # Settings. The 3 AM scan has no other way to tell anyone: if SMTP is
    # the broken part, the notification email is exactly what can't arrive.
    last_problem = Column(Text, nullable=True)
    last_problem_at = Column(DateTime(timezone=True), nullable=True)
    # Language for the notification emails ("en" or "fr"): the interface
    # language of whoever last saved these settings. The daily scan has no
    # request to take a language from.
    language = Column(String, nullable=False, default="en")
    # Addresses recipes were recently emailed to (Share -> Email PDF), most
    # recent first, as a JSON list. Offered as suggestions in the send form
    # and editable in Settings.
    recent_recipients = Column(Text, nullable=False, default="[]")


class EmailNotificationQueueItem(Base):
    """One pending result line (a successful ingest or a parse failure)
    awaiting the next notification email. Batched together and cleared
    once actually sent -- see main.py's cooldown/flush logic. Never
    dropped: if sending fails, items stay queued and are retried on the
    next scan rather than lost."""
    __tablename__ = "email_notification_queue"

    id = Column(Integer, primary_key=True)
    success = Column(Boolean, nullable=False)
    message = Column(Text, nullable=False)
    # A note, neither saved nor failed: a batch email's links not followed
    # (review-0248 N3). Listed apart; not counted in the subject.
    note = Column(Boolean, nullable=False, default=False, server_default="0")
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class HttpsSettings(Base):
    """Singleton row (id=1) for the optional HTTPS set up in Settings. The
    DNS host login is NOT here: it comes from the environment (.env). See
    https_setup.py."""
    __tablename__ = "https_settings"

    id = Column(Integer, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)
    domain = Column(String, nullable=True)          # e.g. pantry.example.com
    lan_address = Column(String, nullable=True)     # what the A record points at
    email = Column(String, nullable=True)           # for Let's Encrypt
    public_port = Column(Integer, nullable=False, default=8443)  # for the link only
    # The A record value this app last wrote: it only ever changes a record
    # it created, never one that was already there.
    a_record_value = Column(String, nullable=True)
    state = Column(String, nullable=False, default="off")   # off / ready / error
    last_error = Column(Text, nullable=True)
    cert_expires_at = Column(DateTime(timezone=True), nullable=True)


class PickerSettings(Base):
    """Singleton row (id=1): Settings -> What to eat?, the switch for the
    read-only picker page on its own port (picker.py). Off until turned on;
    a database from before it has no table, and create_all() adds one."""
    __tablename__ = "picker_settings"

    id = Column(Integer, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)


class BackupSchedule(Base):
    """Singleton row (id=1): Settings -> Backup, restore and import -> Automatic
    backups (scheduled_backup.py). Off until turned on; a database from
    before it has no table, and create_all() adds one."""
    __tablename__ = "backup_schedule"

    id = Column(Integer, primary_key=True)
    enabled = Column(Boolean, nullable=False, default=False)
    hour = Column(Integer, nullable=False, default=3)      # local time (TZ), 0-23
    keep = Column(Integer, nullable=False, default=7)      # newest backups kept
    last_run_at = Column(DateTime(timezone=True), nullable=True)
    last_ok = Column(Boolean, nullable=True)
    # The last backup that worked: the schedule counts from it (a failure
    # is tried again, scheduled_backup.due). Claude review round 13.
    last_success_at = Column(DateTime(timezone=True), nullable=True)
    last_message = Column(Text, nullable=True)


class Feed(Base):
    """An RSS or Atom feed on the Feeds page (feeds.py, 0256). Its URL is the
    feed's own address, found from a site's page when that was given. A
    database from before it has no table, and create_all() adds one."""
    __tablename__ = "feeds"

    id = Column(Integer, primary_key=True)
    url = Column(String, nullable=False, unique=True)
    # Where the address last led, after redirects (add, each full refresh):
    # another address for the same feed is "already in your feeds".
    final_url = Column(String, nullable=True)
    name = Column(String, nullable=False)
    # Conditional GET. Cleared in a backup, so the first refresh after a
    # restore fetches every feed in full (backup.leave_out_feed_items).
    etag = Column(String, nullable=True)
    last_modified = Column(String, nullable=True)
    created_at = Column(DateTime, nullable=False)
    # The latest refresh: refreshed / not_changed / empty / nothing_recent /
    # failed / not_reached, why it failed, how many items it added, and
    # whether the 50-item cap left items out.
    last_refreshed_at = Column(DateTime, nullable=True)
    last_status = Column(String, nullable=True)
    last_error = Column(Text, nullable=True)
    last_new = Column(Integer, nullable=False, default=0)
    trimmed = Column(Boolean, nullable=False, default=False)
    # Keyword rules of this feed's own (0275, a JSON list), beside the ones
    # for every feed (FeedSettings); and how many new items the latest
    # refresh dismissed by a rule.
    rules = Column(Text, nullable=False, default="[]", server_default="[]")
    # The ones switched off (0308, a JSON list of rules from `rules`): kept,
    # not applied.
    rules_off = Column(Text, nullable=False, default="[]", server_default="[]")
    last_ruled = Column(Integer, nullable=False, default=0, server_default="0")


class Staples(Base):
    """Singleton row (id=1): What can I make with…'s staples (0278, a JSON
    list), counted as on hand while enabled. Made with the built-in list
    the first time it's read (have.staples_row); a database from before it
    has no table, and create_all() adds one."""
    __tablename__ = "staples"

    id = Column(Integer, primary_key=True)
    items = Column(Text, nullable=False, default="[]", server_default="[]")
    # The ones switched off (0310, a JSON list of items from `items`): kept,
    # not counted as on hand. `enabled` still switches them all.
    off = Column(Text, nullable=False, default="[]", server_default="[]")
    enabled = Column(Boolean, nullable=False, default=True, server_default="1")


class FeedSettings(Base):
    """Singleton row (id=1): the keyword rules for every feed (0275, a JSON
    list); a database from before it has no table, and create_all() adds
    one."""
    __tablename__ = "feed_settings"

    id = Column(Integer, primary_key=True)
    rules = Column(Text, nullable=False, default="[]", server_default="[]")
    rules_off = Column(Text, nullable=False, default="[]", server_default="[]")      # 0308, as Feed's


class FeedItem(Base):
    """One item of a feed, kept 30 days (feeds.py). Unique by feed and
    identifier (the guid, else the link), and by feed and link: the
    database ignores a second copy (INSERT OR IGNORE), whichever way the
    feed identifies it this time. AUTOINCREMENT: an id is never reused, so
    a preview cached for an item can't be saved under a later one, and
    "Mark all seen" up to an id leaves out items added since."""
    __tablename__ = "feed_items"
    __table_args__ = (
        UniqueConstraint("feed_id", "identifier", name="uq_feed_item_identifier"),
        Index("uq_feed_item_link", "feed_id", "link", unique=True, sqlite_where=text("link IS NOT NULL")),
        Index("ix_feed_items_state_effective", "state", "effective_at"),
        Index("ix_feed_items_recipe_id", "recipe_id"),
        {"sqlite_autoincrement": True},
    )

    id = Column(Integer, primary_key=True)
    feed_id = Column(Integer, ForeignKey("feeds.id", ondelete="CASCADE"), nullable=False)
    identifier = Column(Text, nullable=False)
    title = Column(Text, nullable=False, default="")
    summary = Column(Text, nullable=False, default="")
    link = Column(Text, nullable=True)
    thumbnail_url = Column(Text, nullable=True)
    published_at = Column(DateTime, nullable=True)        # only a usable date: past, and readable
    first_seen_at = Column(DateTime, nullable=False)
    # The published date if usable, else first seen; set once, at insert.
    # Shown, sorted on and purged by.
    effective_at = Column(DateTime, nullable=False)
    # new / seen / dismissed / added / cleared (feeds.STATES)
    state = Column(String, nullable=False, default="new")
    # The last refresh whose feed listed it (a 304 counts). An undated item
    # stays while its feed lists it, not 30 days from first seen: purged,
    # it would come back as new, a dismissed one undismissed (review-0258).
    listed_at = Column(DateTime, nullable=True)
    # The keyword rule that dismissed it when it was first stored (0275);
    # cleared by Restore.
    dismissed_by = Column(Text, nullable=True)
    # The recipe saved from it (state added). No foreign key: a trigger
    # (init_db.FEED_TRIGGER_SQL) sets the item back to seen when that recipe
    # is deleted for good, by whatever path.
    recipe_id = Column(Integer, nullable=True)
    # Whether the post's page gave a recipe (0303): checked after each
    # refresh, and by every preview. None: not known yet. False keeps it out
    # of What to eat? and marks it on the Feeds page, with the reason.
    readable = Column(Boolean, nullable=True)
    unreadable_reason = Column(Text, nullable=True)
    # The last check, whatever its outcome: a site that didn't answer is
    # tried again a day later, not at every refresh.
    checked_at = Column(DateTime, nullable=True)


@event.listens_for(Session, "do_orm_execute")
def _hide_recently_deleted(state):
    """Recipes in Recently deleted are left out of every ORM query --
    lists, search, counts, the picker, exports, duplicate checks, learning,
    Session.get() -- in one place rather than a filter in each. Queries
    that need them (Recently deleted itself, its sweep, the uploads
    sweep) say so with .execution_options(include_deleted=True). Raw SQL
    and queries on the recipe_tags table alone don't pass through here."""
    if (state.is_select and not state.is_column_load
            and not state.execution_options.get("include_deleted", False)):
        state.statement = state.statement.options(
            with_loader_criteria(Recipe, lambda cls: cls.deleted_at.is_(None), include_aliases=True))


@event.listens_for(Session, "before_flush")
def _vegetarian_rule(session, flush_context, instances):
    """Vegetarian is never kept beside a meat or fish tag (owner, 0280),
    whatever saved the recipe: the edit form, Tags… on selected recipes, a
    merge, an import, Add suggested tags. The meat or fish tag wins: the
    tagger's Vegetarian only means "no meat word found"."""
    from sqlalchemy import inspect as sa_inspect
    from .ingestion.tagger import meat_tag_names
    meat = None
    for obj in list(session.new) + list(session.dirty):
        if not isinstance(obj, Recipe):
            continue
        if obj not in session.new and not sa_inspect(obj).attrs.tags.history.has_changes():
            continue
        if meat is None:
            meat = meat_tag_names()
        tags = list(obj.tags)
        veg = [t for t in tags if t.name == "Vegetarian" and t.category == "main_ingredient"]
        if veg and any(t not in veg and (t.rules_out_vegetarian or (t.category == "main_ingredient" and t.name in meat))
                       for t in tags):
            obj.tags = [t for t in tags if t not in veg]
            obj.tags_text = " ".join(t.name for t in obj.tags)
