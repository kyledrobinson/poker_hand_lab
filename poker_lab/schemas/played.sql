-- Played-hand database. Portable SQL: TEXT, INTEGER and REAL, plus BYTEA for compressed text (booleans are 0/1, times are ISO-8601 UTC text,
-- JSON is stored as text), so the same schema can be created on PostgreSQL later.
-- Migrations are forward-only. Each "-- migration N" section runs once, in order, and is recorded in schema_version.

-- migration 1
CREATE TABLE schema_version (
    version    INTEGER NOT NULL PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE meta (
    key   TEXT NOT NULL PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE sessions (
    id      TEXT NOT NULL PRIMARY KEY,
    started TEXT NOT NULL,
    ended   TEXT NOT NULL,
    name    TEXT NOT NULL,
    hero    TEXT NOT NULL,
    notes   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE hands (
    id                TEXT NOT NULL PRIMARY KEY,
    session_id        TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    seq               INTEGER NOT NULL,
    played_at         TEXT NOT NULL,
    source            TEXT NOT NULL,            -- play, practice or design
    game              TEXT NOT NULL,
    small_blind       INTEGER NOT NULL,
    big_blind         INTEGER NOT NULL,
    ante              INTEGER NOT NULL,
    players           INTEGER NOT NULL,
    hero_seat         INTEGER NOT NULL,         -- index in the record's player list (small blind first)
    hero_position     TEXT NOT NULL,
    opponent_profile  TEXT NOT NULL,
    seed              TEXT NOT NULL,
    hero_cards        TEXT NOT NULL,            -- e.g. "AsKd"
    board             TEXT NOT NULL,            -- the final board, e.g. "2c7d9hJsKs"
    result_chips      INTEGER NOT NULL,
    result_bb         REAL NOT NULL,
    went_to_showdown  INTEGER NOT NULL,         -- 1 when the hero's own hand was shown down
    record_json       TEXT NOT NULL,            -- the exact replayable hand record
    record_digest     TEXT NOT NULL UNIQUE,     -- sha256 of the canonical record and the played block (see played.py)
    meta_json         TEXT NOT NULL,            -- the played block: who, when, stakes, result
    UNIQUE (session_id, seq)
);

CREATE TABLE actions (
    hand_id      TEXT NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    idx          INTEGER NOT NULL,
    street       TEXT NOT NULL,
    seat         INTEGER NOT NULL,
    is_hero      INTEGER NOT NULL,
    action       TEXT NOT NULL,                 -- fold, check, call, bet, raise or all-in
    amount       INTEGER NOT NULL,
    to_call      INTEGER NOT NULL,
    pot_before   INTEGER NOT NULL,
    stack_before INTEGER NOT NULL,
    PRIMARY KEY (hand_id, idx)
);

CREATE TABLE evaluations (
    hand_id           TEXT NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    evaluator         TEXT NOT NULL,
    evaluator_version INTEGER NOT NULL,
    params_digest     TEXT NOT NULL,
    created           TEXT NOT NULL,
    result_json       TEXT NOT NULL,
    PRIMARY KEY (hand_id, evaluator, evaluator_version, params_digest)
);

CREATE TABLE evaluation_decisions (
    hand_id           TEXT NOT NULL,
    evaluator         TEXT NOT NULL,
    evaluator_version INTEGER NOT NULL,
    params_digest     TEXT NOT NULL,
    idx               INTEGER NOT NULL,
    pot_odds          REAL,
    equity            REAL,
    basis             TEXT,
    flag              TEXT,
    call_ev           REAL,
    PRIMARY KEY (hand_id, evaluator, evaluator_version, params_digest, idx),
    FOREIGN KEY (hand_id, evaluator, evaluator_version, params_digest)
        REFERENCES evaluations(hand_id, evaluator, evaluator_version, params_digest) ON DELETE CASCADE
);

CREATE INDEX hands_by_session ON hands (session_id, seq);
CREATE INDEX hands_by_game ON hands (game);
CREATE INDEX hands_by_played_at ON hands (played_at);
CREATE INDEX hands_by_hero_cards ON hands (hero_cards);
CREATE INDEX actions_by_hand ON actions (hand_id);

-- migration 2
-- Solves of reviewed hands ("Solve this hand"). The solve itself (its regrets and strategy sums, and the answer laid
-- over the hand) lives in files under <out>/solves/<id>/; this table says what each one is and how far it got.
CREATE TABLE solves (
    id                 TEXT NOT NULL PRIMARY KEY,
    hand_ref           TEXT NOT NULL,           -- played: "<session id>/<hand id>"; library: the library hand id
    source             TEXT NOT NULL,           -- played or library
    title              TEXT NOT NULL,
    street             TEXT NOT NULL,           -- the street the solve starts on: flop, turn or river
    inputs_json        TEXT NOT NULL,           -- the solve's inputs (board, pot, stack, ranges, sizes) and the hand's line
    inputs_digest      TEXT NOT NULL,
    engine             TEXT NOT NULL,           -- river, turn or flop
    engine_version     INTEGER NOT NULL,
    status             TEXT NOT NULL,           -- queued, running, done, stopped, interrupted or error
    stop_reason        TEXT NOT NULL DEFAULT '',-- target, time, stopped, restarted
    started            TEXT NOT NULL,
    finished           TEXT,
    iterations         INTEGER NOT NULL DEFAULT 0,
    exploitability_pct REAL,                    -- percent of the pot, from the exact best response
    target_pct         REAL NOT NULL DEFAULT 0.5,
    budget_seconds     REAL,                    -- NULL: until the target
    seconds            REAL NOT NULL DEFAULT 0,
    path               TEXT NOT NULL,           -- folder name under <out>/solves
    progress_json      TEXT NOT NULL DEFAULT '[]',
    note               TEXT NOT NULL DEFAULT ''
);

CREATE INDEX solves_by_hand ON solves (hand_ref);
CREATE INDEX solves_by_digest ON solves (inputs_digest);

-- migration 3
-- Drills (Solver tab). A run is a seeded list of questions; each answer keeps the question as it was asked, the answer, the
-- grade and the id and version of the answer key it was graded against, so a run can be re-graded when a chart or a solve
-- changes. A re-grade moves the grade it replaces into drill_grade_history.
CREATE TABLE drill_runs (
    id            TEXT NOT NULL PRIMARY KEY,
    created       TEXT NOT NULL,
    finished      TEXT,
    kind          TEXT NOT NULL,                -- shove, chart, solved or deck
    seed          TEXT NOT NULL,
    planned       INTEGER NOT NULL,             -- 10, 25 or 50 questions; 0 is until stopped (a deck: until it is empty)
    timer_seconds INTEGER NOT NULL DEFAULT 0,
    setup_json    TEXT NOT NULL,
    version       INTEGER NOT NULL,             -- the question-generation version
    repeat_of     TEXT
);

CREATE TABLE drill_answers (
    run_id         TEXT NOT NULL REFERENCES drill_runs(id) ON DELETE CASCADE,
    n              INTEGER NOT NULL,
    answered       TEXT NOT NULL,
    type           TEXT NOT NULL,               -- the key the question was graded against: shove, chart or solved
    qkey           TEXT NOT NULL,               -- identifies the exact question (used by the missed-hands deck)
    question_json  TEXT NOT NULL,
    answer         TEXT NOT NULL,               -- the action id; empty when the timer ran out
    millis         INTEGER,
    grade          TEXT NOT NULL,               -- correct, mixed, wrong or timeout
    freq           REAL,                        -- how often the key takes the answer given
    ev_given_up_bb REAL,
    key_id         TEXT NOT NULL,
    key_version    TEXT NOT NULL,
    key_label      TEXT NOT NULL,
    detail_json    TEXT NOT NULL,
    graded         TEXT NOT NULL,
    PRIMARY KEY (run_id, n)
);

CREATE TABLE drill_grade_history (
    run_id         TEXT NOT NULL,
    n              INTEGER NOT NULL,
    rev            INTEGER NOT NULL,
    graded         TEXT NOT NULL,
    key_id         TEXT NOT NULL,
    key_version    TEXT NOT NULL,
    key_label      TEXT NOT NULL,
    grade          TEXT NOT NULL,
    freq           REAL,
    ev_given_up_bb REAL,
    detail_json    TEXT NOT NULL,
    PRIMARY KEY (run_id, n, rev),
    FOREIGN KEY (run_id, n) REFERENCES drill_answers(run_id, n) ON DELETE CASCADE
);

CREATE INDEX drill_answers_by_key ON drill_answers (qkey, answered);
CREATE INDEX drill_runs_by_created ON drill_runs (created);

-- migration 4
-- Imported text hand histories (Hands tab, Played, "Import hand histories"). One row per file or pasted text; the report of what
-- was found, what was stored and what failed (with line numbers and reasons) is kept in report_json. kept_text holds the
-- original text only when the person ticked "Keep the original text"; it is NULL otherwise.
CREATE TABLE imports (
    id              TEXT NOT NULL PRIMARY KEY,
    imported_at     TEXT NOT NULL,
    filename        TEXT NOT NULL,
    format          TEXT NOT NULL,
    text_digest     TEXT NOT NULL,
    hands_ok        INTEGER NOT NULL,
    hands_failed    INTEGER NOT NULL,
    hands_duplicate INTEGER NOT NULL DEFAULT 0,
    options_json    TEXT NOT NULL DEFAULT '{}',
    report_json     TEXT NOT NULL DEFAULT '{}',
    kept_text       TEXT
);

CREATE TABLE import_hands (
    import_id TEXT NOT NULL REFERENCES imports(id) ON DELETE CASCADE,
    hand_id   TEXT NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    line_from INTEGER NOT NULL,
    line_to   INTEGER NOT NULL,
    PRIMARY KEY (import_id, hand_id)
);

CREATE INDEX imports_by_time ON imports (imported_at);
CREATE INDEX import_hands_by_hand ON import_hands (hand_id);


-- migration 5
-- Compressed storage, what-if annotations, unfinished hands and the deal log (docs/RABBIT_CARDSUP_SPEC.md, docs/DATA_STORAGE.md).
-- Binary columns are declared BYTEA: SQLite keeps the bytes as they are and PostgreSQL has the same type.
-- A row is stored either way: record_z (zlib, level 9, over the canonical JSON) with record_json cleared to '', or, for a row
-- not converted yet, the text in record_json and record_z NULL. The same holds for evaluations.result_z / result_json.
-- Everything reads through played.record_text() / played.result_text(), never the columns directly.
ALTER TABLE hands ADD COLUMN record_z BYTEA;
ALTER TABLE hands ADD COLUMN status TEXT NOT NULL DEFAULT 'complete';      -- live, complete or abandoned
ALTER TABLE hands ADD COLUMN cards_up INTEGER NOT NULL DEFAULT 0;           -- 1: the person saw every hand's cards (study mode)
ALTER TABLE hands ADD COLUMN staged INTEGER NOT NULL DEFAULT 0;             -- 1: the person set cards before the deal
ALTER TABLE evaluations ADD COLUMN result_z BYTEA;

-- What-if annotations kept beside a hand, never part of its record or digest (rabbit cards, run-it-again results, the
-- deck order a finished hand would have dealt next).
CREATE TABLE annotations (
    hand_id TEXT NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    kind    TEXT NOT NULL,
    created TEXT NOT NULL,
    data_z  BYTEA NOT NULL,
    PRIMARY KEY (hand_id, kind)
);

-- Append-only: one row for every hand dealt on this site, written at the moment of the deal.
CREATE TABLE deal_log (
    id        TEXT NOT NULL PRIMARY KEY,
    dealt_at  TEXT NOT NULL,
    source    TEXT NOT NULL,
    game      TEXT NOT NULL,
    table_id  TEXT NOT NULL
);

-- The ids of dealt hands the person deleted from the database (so the audit can tell "deleted" from "missing").
CREATE TABLE deal_log_removed (
    id         TEXT NOT NULL PRIMARY KEY,
    removed_at TEXT NOT NULL
);

CREATE INDEX hands_by_status ON hands (status);

-- migration 6
-- Goals tracker (docs/GOALS_SPEC.md). A goal is a target on one metric that is a pure function of the stored rows; everything the
-- metric needs beyond the filters (a drill type, a basis, the time zone, the upper bound of a two-sided goal) is in params_json.
-- A check-in is written when a period closes, so later hands do not change it; "Recalculate history" writes a new revision and keeps
-- the old rows, marked superseded. A period the goal was paused for is recorded with state 'paused' and skipped by streaks.
CREATE TABLE goals (
    id          TEXT NOT NULL PRIMARY KEY,
    created     TEXT NOT NULL,
    title       TEXT NOT NULL,
    metric      TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    target      REAL NOT NULL,
    direction   TEXT NOT NULL,                  -- at_least or at_most
    period      TEXT NOT NULL,                  -- day, week, month, total or by_date
    due         TEXT,                           -- a local date (by_date goals)
    status      TEXT NOT NULL DEFAULT 'active', -- active, paused, done or archived
    notes       TEXT NOT NULL DEFAULT ''
);

CREATE TABLE goal_checkins (
    goal_id      TEXT NOT NULL REFERENCES goals(id) ON DELETE CASCADE,
    period_start TEXT NOT NULL,                 -- the local date the period starts on, or 'total'
    rev          INTEGER NOT NULL DEFAULT 1,
    period_end   TEXT NOT NULL,                 -- the local date of its last day
    state        TEXT NOT NULL,                 -- met, missed, nodata or paused
    value        REAL,
    met          INTEGER NOT NULL,
    computed_at  TEXT NOT NULL,
    stats_digest TEXT NOT NULL,
    superseded   INTEGER NOT NULL DEFAULT 0,
    detail_json  TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (goal_id, period_start, rev)
);

-- Events a goal can count that the hand rows do not hold: a hand reviewed (its viewer stepped to the end, or an annotation saved)
-- and a game concept tested or submitted.
CREATE TABLE hand_events (
    hand_id  TEXT NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    kind     TEXT NOT NULL,                     -- viewed-to-end or annotation
    happened TEXT NOT NULL,
    PRIMARY KEY (hand_id, kind, happened)
);

CREATE TABLE concept_events (
    kind     TEXT NOT NULL,                     -- tested or submitted
    concept  TEXT NOT NULL,                     -- the concept's rules digest
    happened TEXT NOT NULL,
    PRIMARY KEY (kind, concept, happened)
);

CREATE INDEX goal_checkins_by_goal ON goal_checkins (goal_id, superseded, period_start);
CREATE INDEX hand_events_by_time ON hand_events (happened);
CREATE INDEX concept_events_by_time ON concept_events (happened);

-- migration 7
-- Players (docs/PLAYERS_SPEC.md). A player is one name on one source (a site, this site's own play, or one anonymised import); a bot is a
-- player too, one per profile ("Maniac bots"). hand_players has one row per seat of every finished hand: it is filled when a hand is
-- recorded and back-filled for older hands from their stored records, so everything in it can be rebuilt from `hands`.
-- player_keys says which (source, name) pairs a player answers to, so a later hand under the same name goes to the same player
-- (and a merged player keeps answering to every name it absorbed).
CREATE TABLE players (
    id           INTEGER NOT NULL PRIMARY KEY,
    name         TEXT NOT NULL,
    alias        TEXT NOT NULL,
    hidden       INTEGER NOT NULL DEFAULT 0,
    first_seen   TEXT NOT NULL,
    last_seen    TEXT NOT NULL,
    notes        TEXT NOT NULL DEFAULT '',
    tags         TEXT NOT NULL DEFAULT '',
    source       TEXT NOT NULL DEFAULT '',          -- what the table shows: a site name, Play tab, or a bot group
    is_bot       INTEGER NOT NULL DEFAULT 0,
    bot_profile  TEXT NOT NULL DEFAULT '',
    name_deleted INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE player_keys (
    source    TEXT NOT NULL,
    name      TEXT NOT NULL,
    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
    PRIMARY KEY (source, name)
);

CREATE TABLE hand_players (
    hand_id          TEXT NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    seat             INTEGER NOT NULL,              -- index in the record's player list (small blind first)
    player_id        INTEGER NOT NULL REFERENCES players(id),
    position         TEXT NOT NULL DEFAULT '',
    started_chips    INTEGER NOT NULL,
    result_chips     INTEGER NOT NULL,
    result_bb        REAL NOT NULL,
    went_to_showdown INTEGER NOT NULL,
    won_showdown     INTEGER NOT NULL,
    is_hero          INTEGER NOT NULL,
    is_bot           INTEGER NOT NULL,
    bot_profile      TEXT NOT NULL DEFAULT '',
    all_in           INTEGER NOT NULL DEFAULT 0,    -- 1: this seat put its last chip in during the hand
    cards            TEXT NOT NULL DEFAULT '',      -- the hole cards, only when this seat's hand was shown down
    PRIMARY KEY (hand_id, seat)
);

-- The last merge only, so it can be undone until the next one.
CREATE TABLE player_merges (
    id            INTEGER NOT NULL PRIMARY KEY,
    created       TEXT NOT NULL,
    kept_id       INTEGER NOT NULL,
    absorbed_json TEXT NOT NULL,                    -- the absorbed player's row, its keys and the hand seats that moved
    before_json   TEXT NOT NULL,                    -- the kept player's notes, tags, hidden, first and last seen before
    after_json    TEXT NOT NULL                     -- and right after the merge
);

CREATE INDEX hand_players_by_player ON hand_players (player_id);
CREATE INDEX player_keys_by_player ON player_keys (player_id);

-- migration 8
-- How a solve was computed (Solver tab): the engine that ran it (python, numpy or gpu), the number type, the library and driver
-- versions and the card, any fall-back during the run, and the seconds spent on the GPU. '{}' for solves made before this existed
-- (those ran on the pure-Python engine).
ALTER TABLE solves ADD COLUMN compute_json TEXT NOT NULL DEFAULT '{}';

-- migration 9
-- Mixed-game rotations (docs/MIXED_ROTATION_SPEC.md): a hand played at a rotation table keeps which rotation it was part of and where in it.
-- Rows from before this existed, and hands of a single game, have NULL in all three. The same facts, and more, are in meta_json["rotation"].
ALTER TABLE hands ADD COLUMN rotation_id TEXT;
ALTER TABLE hands ADD COLUMN rotation_name TEXT;
ALTER TABLE hands ADD COLUMN rotation_pos INTEGER;
CREATE INDEX hands_by_rotation ON hands (rotation_id);

-- migration 10
-- Tournaments against the bots (docs/TOURNAMENTS_SPEC.md). `tournaments` has one row per event (state_z is the whole event between
-- hands, zlib-compressed canonical JSON, so an unfinished event survives a restart; result_z is the finishing order once it is over).
-- A hand played at the hero's table keeps which event, level, players left and table it belonged to (NULL for every other hand).
-- The other tables' hands are kept compactly, one compressed row per step; `tournament_points` is the stack graph.
CREATE TABLE tournaments (
    id             TEXT NOT NULL PRIMARY KEY,
    kind           TEXT NOT NULL,                   -- 'sng' or 'mtt'
    game           TEXT NOT NULL,                   -- a game key, or the id of the mix
    game_name      TEXT NOT NULL DEFAULT '',
    structure_json TEXT NOT NULL,
    structure_name TEXT NOT NULL DEFAULT '',
    seed           INTEGER NOT NULL,
    field          INTEGER NOT NULL,
    started        TEXT NOT NULL,
    updated        TEXT NOT NULL,
    finished       TEXT,
    status         TEXT NOT NULL DEFAULT 'running', -- 'running', 'finished' or 'abandoned'
    session_id     TEXT,
    buy_in         INTEGER NOT NULL,                -- play chips
    practice       INTEGER NOT NULL DEFAULT 0,      -- 1: played with the cards up (study), not counted in the history
    steps          INTEGER NOT NULL DEFAULT 0,
    hero_place     INTEGER,
    hero_prize     INTEGER,
    state_z        BYTEA,
    result_z       BYTEA
);
ALTER TABLE hands ADD COLUMN tournament_id TEXT;
ALTER TABLE hands ADD COLUMN level INTEGER;
ALTER TABLE hands ADD COLUMN players_left INTEGER;
ALTER TABLE hands ADD COLUMN table_no INTEGER;
CREATE INDEX hands_by_tournament ON hands (tournament_id, seq);
CREATE TABLE tournament_hands (
    tournament_id TEXT NOT NULL,
    step          INTEGER NOT NULL,
    hands_z       BYTEA NOT NULL,                  -- the hands dealt at the other tables that step, compact
    PRIMARY KEY (tournament_id, step)
);
CREATE TABLE tournament_points (
    tournament_id TEXT NOT NULL,
    step          INTEGER NOT NULL,
    level         INTEGER NOT NULL,
    players_left  INTEGER NOT NULL,
    hero_stack    INTEGER NOT NULL,
    average_stack INTEGER NOT NULL,
    PRIMARY KEY (tournament_id, step)
);
CREATE INDEX tournaments_by_status ON tournaments (status, kind);

-- migration 11
-- Tournaments: the name of the field the opponents were drawn from ("Mixed table", "All Nit", a named mix such as "Tight field", or
-- "Custom mix"), so the history can be read by field mix (docs/TOURNEY_FIELD_SPEC.md, section D). NULL for events played before this existed.
-- The mix itself (the count per style) is in the stored result.
ALTER TABLE tournaments ADD COLUMN mix_name TEXT;

-- migration 12
-- Solver tactics (docs/SOLVER_TACTICS_SPEC.md). `kind` says what a stored solve is: 'solve' (an ordinary solve of a hand), 'locked' (the same
-- spot with some strategies fixed by the person), 'resolve' (a sub-tree solved again from frozen ranges, a child of another solve) or 'size'
-- (one try of a size search). `parent_id` and `parent_node` (the node key inside the parent) are set for a re-solve and its size tries.
-- Rows from before this existed are ordinary solves.
ALTER TABLE solves ADD COLUMN kind TEXT NOT NULL DEFAULT 'solve';
ALTER TABLE solves ADD COLUMN parent_id TEXT;
ALTER TABLE solves ADD COLUMN parent_node TEXT;
CREATE INDEX solves_by_parent ON solves (parent_id);

-- migration 13
-- Active time on the site (docs/HUD_SPEC.md, stage A). One row per local calendar day of the server, area (the tab), tool (the
-- finer part of it) and game: seconds the person was actually there (page visible and input in the last 60 seconds) and the number of
-- beats that carried them. utc_offset is the server's offset from UTC, in minutes, when the row was last written.
CREATE TABLE activity (
    day        TEXT NOT NULL,
    area       TEXT NOT NULL,
    tool       TEXT NOT NULL DEFAULT '',
    game       TEXT NOT NULL DEFAULT '',
    seconds    INTEGER NOT NULL DEFAULT 0,
    beats      INTEGER NOT NULL DEFAULT 0,
    utc_offset INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, area, tool, game)
);
CREATE INDEX activity_by_day ON activity (day);

-- migration 14
-- Hands this account shared on the site's feed (docs/HUD_SPEC.md, stage D): which feed copy came from which hand, so a hand can be shown as shared and
-- taken off the feed. The feed itself is in the site's database and holds none of this account's identifiers.
CREATE TABLE feed_shared (
    hand_id TEXT NOT NULL PRIMARY KEY,
    feed_id TEXT NOT NULL,
    shared  TEXT NOT NULL
);

-- migration 15
-- Study coach (docs/STUDY_COACH_SPEC.md). coach_facts: what the coach worked out for one hand that is costly to work out again (the push/fold and ICM
-- shove-or-fold comparisons and the draw option tables), kept with the version of the code and data it was worked out with so a newer version
-- recomputes it. It is derived data: it goes when the hand goes and is not part of an export. coach_notes: the write-up Claude produced from the
-- coach's numbers for one range and game (opt-in, one per range), with the digest of the findings it was written for so the page can say when it is stale.
CREATE TABLE coach_facts (
    hand_id    TEXT NOT NULL PRIMARY KEY REFERENCES hands(id) ON DELETE CASCADE,
    version    TEXT NOT NULL,
    facts_json TEXT NOT NULL
);
CREATE TABLE coach_notes (
    created       TEXT NOT NULL,
    first_day     TEXT NOT NULL,
    last_day      TEXT NOT NULL,
    game          TEXT NOT NULL DEFAULT '',
    coach_version INTEGER NOT NULL,
    digest        TEXT NOT NULL,
    model         TEXT NOT NULL,
    note          TEXT NOT NULL,
    warnings_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (first_day, last_day, game)
);

-- migration 16
-- Between-hands quiz (docs/READ_QUIZ_SPEC.md): one row per question the person answered or skipped after a hand. `kind` is 1 (how many hands were ahead
-- of yours), 2 (which kind of hand was ahead most often), 3 (your share against the hand shown) or 4 (the two shares of a bet). `choice_json` is the list of
-- buttons pressed (empty when skipped) and `truth_json` the list of true values worked out at the time (a figure and its bucket, or the hand type), so the
-- summary can say which way a guess missed. `grade` is right, close, wrong or skipped. The rows belong to the hand: they go when the hand goes.
CREATE TABLE read_quiz (
    id          TEXT NOT NULL PRIMARY KEY,
    answered    TEXT NOT NULL,
    hand_id     TEXT NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    game        TEXT NOT NULL,
    kind        INTEGER NOT NULL,
    street      TEXT NOT NULL,
    choice_json TEXT NOT NULL DEFAULT '[]',
    truth_json  TEXT NOT NULL DEFAULT '[]',
    grade       TEXT NOT NULL,
    ms          INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX read_quiz_by_hand ON read_quiz (hand_id);
CREATE INDEX read_quiz_by_time ON read_quiz (answered);

-- migration 17
-- Saved mixed-game mixes (docs/MIX_BUILDER_SPEC.md): one row per named mix of this account (this data folder in local mode). `definition_json` holds the games in
-- order (each a game key, or a designed game as "concept:<library id>" with its name, and optionally its own hands or orbits), the change rule, the number of hands, the
-- dealer's-choice scope and the big-bet fraction; it is checked again every time it is read. A game that is gone later is reported by the mix, never an error of the table.
-- Hands played from a mix keep the name it had when they were dealt. Names are unique without regard to case.
CREATE TABLE mixes (
    id              TEXT NOT NULL PRIMARY KEY,
    name            TEXT NOT NULL,
    definition_json TEXT NOT NULL,
    created         TEXT NOT NULL,
    updated         TEXT NOT NULL
);
CREATE UNIQUE INDEX mixes_by_name ON mixes (name COLLATE NOCASE);

-- migration 18
-- Hand journal (docs/JOURNAL_SPEC.md): the person's own notes on hands they played. One row is one entry on one hand and, optionally, one moment in it: `step` is the
-- frame number of the hand's replay (NULL: the whole hand), kept with the street and a short label of that moment so the entry still reads if the replay changes.
-- `kind` is spider (something stood out), mistake (to be remembered) or note. `body` is plain text exactly as typed and `tags_json` a list of short plain strings.
-- `last_reread` is when the person last marked a mistake as re-read (NULL: never). The rows belong to the hand: they go when the hand or its session goes. They are
-- private to the account: nothing here is read by the feed, the site's totals or any admin page, and an export leaves them out unless asked.
CREATE TABLE journal (
    id          TEXT NOT NULL PRIMARY KEY,
    hand_id     TEXT NOT NULL REFERENCES hands(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,
    step        INTEGER,
    step_street TEXT NOT NULL DEFAULT '',
    step_label  TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL DEFAULT '',
    tags_json   TEXT NOT NULL DEFAULT '[]',
    created     TEXT NOT NULL,
    edited      TEXT NOT NULL,
    last_reread TEXT
);
CREATE INDEX journal_by_hand ON journal (hand_id, step);
CREATE INDEX journal_by_created ON journal (created);

-- migration 19
-- Tournament tracker (docs/TOURNEY_TRACKER_SPEC.md): the person's own record of real-money tournament entries. Money is whole cents, never a float. `tracker_events` are things
-- played again and again (buy_in is what goes to the prize pool, fee is the site's cut, both per bullet, in `currency`). `payouts_json` is NULL or {"kind": "percent", "values":
-- basis points by place} or {"kind": "amounts", "values": cents by place}. `tracker_entries` are what was played: each keeps its own copy of the name, buy-in and fee (changing an event
-- later never rewrites a result), `bullets` is how many times it was bought (each costs buy_in + fee), `cashed` and `bounty` are what came back. `event_id` is NULL for a one-off name
-- and when the event is deleted. Private to the account: nothing here is read by the feed, the site's totals or any admin page.
CREATE TABLE tracker_events (
    id           TEXT NOT NULL PRIMARY KEY,
    name         TEXT NOT NULL,
    site         TEXT NOT NULL DEFAULT '',
    game         TEXT NOT NULL DEFAULT '',
    buy_in       INTEGER NOT NULL CHECK (buy_in >= 0),
    fee          INTEGER NOT NULL CHECK (fee >= 0),
    currency     TEXT NOT NULL DEFAULT 'CAD',
    field        INTEGER,
    payouts_json TEXT,
    created      TEXT NOT NULL,
    updated      TEXT NOT NULL
);
CREATE UNIQUE INDEX tracker_events_by_name ON tracker_events (name COLLATE NOCASE);
CREATE TABLE tracker_entries (
    id        TEXT NOT NULL PRIMARY KEY,
    event_id  TEXT REFERENCES tracker_events(id) ON DELETE SET NULL,
    name      TEXT NOT NULL,
    site      TEXT NOT NULL DEFAULT '',
    game      TEXT NOT NULL DEFAULT '',
    currency  TEXT NOT NULL DEFAULT 'CAD',
    day       TEXT NOT NULL,
    bullets   INTEGER NOT NULL DEFAULT 1 CHECK (bullets >= 1),
    buy_in    INTEGER NOT NULL CHECK (buy_in >= 0),
    fee       INTEGER NOT NULL CHECK (fee >= 0),
    field     INTEGER,
    place     INTEGER,
    cashed    INTEGER NOT NULL DEFAULT 0 CHECK (cashed >= 0),
    bounty    INTEGER NOT NULL DEFAULT 0 CHECK (bounty >= 0),
    note      TEXT NOT NULL DEFAULT '',
    tags_json TEXT NOT NULL DEFAULT '[]',
    created   TEXT NOT NULL,
    edited    TEXT NOT NULL
);
CREATE INDEX tracker_entries_by_day ON tracker_entries (day);
CREATE INDEX tracker_entries_by_event ON tracker_entries (event_id);

-- migration 20
-- Session review (docs/SESSION_REVIEW_SPEC.md): when the person marked a session as reviewed (a UTC ISO-8601 stamp; NULL: not reviewed yet). The session's free-text `notes`
-- column already existed; the review page is where it is written. Both are private to the account: nothing here is read by the feed, the site's totals or any admin page.
ALTER TABLE sessions ADD COLUMN reviewed TEXT;

-- migration 21
-- Open-Face Chinese Pineapple against the bot (docs/OFC_SPEC.md): one row per finished hand, so that hands can be listed and replayed step by step. `session` is the id of the
-- sitting (the same text as a played-hand session id, but this table is its own: nothing here touches `sessions` or `hands`), `n` the hand's number in it. `record_json` is the
-- whole replayable record (deal, every placement and discard, the final rows and the points breakdown). The points are the person's (seat 0) and the bot's, for the lists.
-- Private to the account: nothing here is read by the feed, the site's totals or any admin page.
CREATE TABLE ofc_hands (
    session      TEXT NOT NULL,
    n            INTEGER NOT NULL,
    played       TEXT NOT NULL,
    seed         INTEGER NOT NULL,
    hero_points  INTEGER NOT NULL,
    bot_points   INTEGER NOT NULL,
    hero_foul    INTEGER NOT NULL DEFAULT 0,
    bot_foul     INTEGER NOT NULL DEFAULT 0,
    hero_fl      INTEGER NOT NULL DEFAULT 0,
    bot_fl       INTEGER NOT NULL DEFAULT 0,
    record_json  TEXT NOT NULL,
    PRIMARY KEY (session, n)
);
CREATE INDEX ofc_by_played ON ofc_hands (played);

-- migration 22
-- Win rate (docs/WINRATE_SPEC.md): one row per hand the person's own results are worked out from, so a win-rate page is one SQL aggregation over indexed columns.
-- It is derived data: written when a hand is stored (played here or imported), back-filled for older hands by a job, and rebuildable from `hands`. `counted` is 0 for a hand that
-- has no row of figures (no known hero seat, a game without flop streets, a record that cannot be read); such a row only records that the hand was looked at.
-- `adj_chips` / `adj_bb` are the result with the all-in adjustment applied where it could be worked out (see ev_state: actual, pending, adjusted or not_adjusted), else the actual result;
-- `ev_input` holds what the calculator needs for a pending hand (the hands, the board, the pot and the contribution) until it has been worked out.
-- `unbalanced` is 1 for an imported hand whose chips did not add up (it is left out of every figure); `partial` is 1 for a hand whose stored record stops before the showdown.
-- Private to the account: nothing here is read by the feed, the site's totals or any admin page.
CREATE TABLE hand_facts (
    hand_id          TEXT NOT NULL PRIMARY KEY REFERENCES hands(id) ON DELETE CASCADE,
    counted          INTEGER NOT NULL DEFAULT 1,
    version          INTEGER NOT NULL DEFAULT 1,
    session_id       TEXT NOT NULL DEFAULT '',
    seq              INTEGER NOT NULL DEFAULT 0,
    played_at        TEXT NOT NULL DEFAULT '',
    day              TEXT NOT NULL DEFAULT '',
    origin           TEXT NOT NULL DEFAULT 'played',
    site             TEXT NOT NULL DEFAULT '',
    site_hand_id     TEXT NOT NULL DEFAULT '',
    tournament       INTEGER NOT NULL DEFAULT 0,
    tournament_id    TEXT NOT NULL DEFAULT '',
    buy_in           INTEGER,
    game             TEXT NOT NULL DEFAULT '',
    unit             TEXT NOT NULL DEFAULT 'chips',
    big_blind        INTEGER NOT NULL DEFAULT 0,
    table_size       INTEGER NOT NULL DEFAULT 0,
    position         TEXT NOT NULL DEFAULT '',
    stack_bb         REAL NOT NULL DEFAULT 0,
    eff_bb           REAL NOT NULL DEFAULT 0,
    bucket           INTEGER NOT NULL DEFAULT 0,
    vpip             INTEGER NOT NULL DEFAULT 0,
    pfr              INTEGER NOT NULL DEFAULT 0,
    three_bet_chance INTEGER NOT NULL DEFAULT 0,
    three_bet        INTEGER NOT NULL DEFAULT 0,
    saw_flop         INTEGER NOT NULL DEFAULT 0,
    went_sd          INTEGER NOT NULL DEFAULT 0,
    won_sd           INTEGER NOT NULL DEFAULT 0,
    pf_action        TEXT NOT NULL DEFAULT '',
    ip               INTEGER,
    result_chips     INTEGER NOT NULL DEFAULT 0,
    result_bb        REAL NOT NULL DEFAULT 0,
    adj_chips        REAL NOT NULL DEFAULT 0,
    adj_bb           REAL NOT NULL DEFAULT 0,
    ev_state         TEXT NOT NULL DEFAULT 'actual',
    ev_input         TEXT,
    ran_twice        INTEGER NOT NULL DEFAULT 0,
    unbalanced       INTEGER NOT NULL DEFAULT 0,
    partial          INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX hand_facts_by_time ON hand_facts (played_at, session_id, seq, hand_id);
CREATE INDEX hand_facts_by_bucket ON hand_facts (bucket);
CREATE INDEX hand_facts_by_position ON hand_facts (position);
CREATE INDEX hand_facts_by_size ON hand_facts (table_size);
CREATE INDEX hand_facts_by_game ON hand_facts (game);
CREATE INDEX hand_facts_by_kind ON hand_facts (tournament, origin, site);
CREATE INDEX hand_facts_by_site_hand ON hand_facts (site, site_hand_id);
CREATE INDEX hand_facts_by_state ON hand_facts (ev_state);
CREATE INDEX hand_facts_by_day ON hand_facts (day);

-- migration 23
-- Open-Face with three players (docs/MORE_GAMES2_SPEC.md): the same table, with columns added. `players` is 2 (every hand stored before this) or 3; for a three-handed hand `bot2_points`, `bot2_foul` and
-- `bot2_fl` are the second bot's points, foul and Fantasyland, as `bot_points`, `bot_foul` and `bot_fl` are the first bot's (a two-handed hand leaves them at 0). `hero_points` is the person's total
-- over their two pairings. The replayable record in `record_json` carries every seat. Private to the account, like the rest of the table.
ALTER TABLE ofc_hands ADD COLUMN players INTEGER NOT NULL DEFAULT 2;
ALTER TABLE ofc_hands ADD COLUMN bot2_points INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ofc_hands ADD COLUMN bot2_foul INTEGER NOT NULL DEFAULT 0;
ALTER TABLE ofc_hands ADD COLUMN bot2_fl INTEGER NOT NULL DEFAULT 0;

-- migration 24
-- Win rate, part two (docs/WINRATE2_SPEC.md): what the Preflop range grid and the Hand strength tab are counted from, added to the derived table `hand_facts` (rebuildable from `hands`; the
-- back-fill job writes them for older rows, which carry version 1 until it has). `hole_class` is the starting-hand class of a Hold'em hand ('AKs', 'QQ', '72o'), empty for every other game.
-- `open_chance` is 1 when the person's first pre-flop action came with every earlier player folded (no call and no raise before it), `open_raise` when that action was a bet, raise or all in.
-- `str_flop`, `str_turn`, `str_river` are the strength group (poker_lab/handstrength.py) on each street the person saw, `str_sd` the group at a showdown the person went to; empty when
-- there was none. `cont_*` is 1 when the person put chips in on that street (bet, raise, call), 0 when they only checked or folded, NULL when they had no decision there.
ALTER TABLE hand_facts ADD COLUMN hole_class TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN open_chance INTEGER NOT NULL DEFAULT 0;
ALTER TABLE hand_facts ADD COLUMN open_raise INTEGER NOT NULL DEFAULT 0;
ALTER TABLE hand_facts ADD COLUMN str_flop TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN str_turn TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN str_river TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN str_sd TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN cont_flop INTEGER;
ALTER TABLE hand_facts ADD COLUMN cont_turn INTEGER;
ALTER TABLE hand_facts ADD COLUMN cont_river INTEGER;
CREATE INDEX hand_facts_by_class ON hand_facts (hole_class);
CREATE INDEX hand_facts_by_flop ON hand_facts (str_flop);

-- migration 25
-- Find the outliers (docs/OUTLIERS_SPEC.md): what the pre-flop and flop lines of the Win rate page are counted from, added to the derived table `hand_facts` (rebuildable from `hands`; the
-- back-fill job writes them for older rows, which carry version 2 until it has). All are empty (or 0) when the hand had no such decision. See poker_lab/lines.py for the definitions.
-- `pf_open`, `pf_limp`, `pf_cold`, `pf_sq`: the person's first pre-flop action (raise, call or fold) when it was a first-in decision, a decision with no raise yet, one facing a raise from a seat
-- that is not a blind, or one facing exactly one raise with a call after it. `pf_vs3`: the answer (call, fold, raise) to a 3-bet after the person's own opening raise. `pf_four`: raise or other
-- where a 4-bet or more was possible. `fl_players`: players who saw the flop. `fl_cbet`, `fl_vs_cbet`, `fl_probe`, `fl_donk`, `fl_xr`, `tn_barrel`: the person's action at each flop or turn
-- decision (bet, check, fold, call, raise). `last_in`: the street of the last chips the person put in on purpose.
ALTER TABLE hand_facts ADD COLUMN pf_open TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN pf_limp TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN pf_cold TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN pf_sq TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN pf_vs3 TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN pf_four TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN fl_players INTEGER NOT NULL DEFAULT 0;
ALTER TABLE hand_facts ADD COLUMN fl_cbet TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN fl_vs_cbet TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN fl_probe TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN fl_donk TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN fl_xr TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN tn_barrel TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN last_in TEXT NOT NULL DEFAULT '';

-- migration 26
-- Tournament results from hand histories (docs/TOURNEY_IMPORT_SPEC.md). `tracker_entries` gets the link to the imported hands: `tournament_id` is the digits of the site's tournament number
-- ('' for an entry typed by hand with none) and `tournament_site` the site label the hands carry ('' when not known); `origin` is where a proposal came from ('hands', 'summary', or '' for
-- an entry the person wrote). `tourney_summaries` keeps what a tournament summary text file said, one row per site and tournament number (a column the file did not give is NULL, never a
-- guess; money is whole cents). `tourney_dismissed` remembers a proposal the person dismissed. Private to the account: nothing here is read by the feed, the site's totals or any admin page.
ALTER TABLE tracker_entries ADD COLUMN tournament_site TEXT NOT NULL DEFAULT '';
ALTER TABLE tracker_entries ADD COLUMN tournament_id TEXT NOT NULL DEFAULT '';
ALTER TABLE tracker_entries ADD COLUMN origin TEXT NOT NULL DEFAULT '';
CREATE INDEX tracker_entries_by_tournament ON tracker_entries (tournament_id);
CREATE TABLE tourney_summaries (
    site          TEXT NOT NULL DEFAULT '',
    tournament_id TEXT NOT NULL,
    name          TEXT NOT NULL DEFAULT '',
    buy_in        INTEGER,
    fee           INTEGER,
    parts_json    TEXT NOT NULL DEFAULT '[]',
    currency      TEXT,
    entrants      INTEGER,
    prize_pool    INTEGER,
    started       TEXT,
    place         INTEGER,
    prize         INTEGER,
    bounty        INTEGER,
    reentries     INTEGER,
    formats_json  TEXT NOT NULL DEFAULT '[]',
    notes_json    TEXT NOT NULL DEFAULT '[]',
    source        TEXT NOT NULL DEFAULT '',
    imported      TEXT NOT NULL,
    PRIMARY KEY (site, tournament_id)
);
CREATE TABLE tourney_dismissed (
    site          TEXT NOT NULL DEFAULT '',
    tournament_id TEXT NOT NULL,
    dismissed     TEXT NOT NULL,
    PRIMARY KEY (site, tournament_id)
);

-- migration 27
-- Win rate for Omaha (docs/WINRATE3_SPEC.md): what the Pre-flop groups table and the Omaha Hand strength table are counted from, added to the derived table `hand_facts` (rebuildable from `hands`;
-- the back-fill job writes them for older rows, which carry version 3 or lower until it has). `omaha_groups` is the starting-hand groups of an Omaha hand as a text of tokens
-- (poker_lab/omahagroups.py), empty for every other game. `low_flop`, `low_turn`, `low_river`, `low_sd` are 1 when the hand made a qualifying eight-or-better low on that street (or at the
-- showdown), 0 when it did not, NULL for a game with no low half or a street the person did not see. The strength groups in `str_*` are now also written for Omaha hands.
ALTER TABLE hand_facts ADD COLUMN omaha_groups TEXT NOT NULL DEFAULT '';
ALTER TABLE hand_facts ADD COLUMN low_flop INTEGER;
ALTER TABLE hand_facts ADD COLUMN low_turn INTEGER;
ALTER TABLE hand_facts ADD COLUMN low_river INTEGER;
ALTER TABLE hand_facts ADD COLUMN low_sd INTEGER;
