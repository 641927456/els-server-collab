"""Recognize the closed 518 ledger's three abort-only SQLite guards."""

_LEDGER = 'activity518_facts'
_HIGHWATER = "(SELECT json_extract(binding,'$.highwater') FROM activity518_fact_archive WHERE campaign='combined-518')"
_GUARDS = {
    f'archive_anchor_{event.lower()}': (
        f'CREATE TRIGGER archive_anchor_{event.lower()} BEFORE {event} ON {_LEDGER}\n'
        f'            WHEN OLD.rowid={_HIGHWATER}\n'
        "            BEGIN SELECT RAISE(ABORT,'Closed attendance rowid anchor'); END"
    )
    for event in ('DELETE', 'UPDATE')
}
_GUARDS['archive_sealed_insert'] = (
    f'CREATE TRIGGER archive_sealed_insert AFTER INSERT ON {_LEDGER}\n'
    '        WHEN NEW.campaign IN (SELECT campaign FROM activity518_fact_archive)\n'
    f'        OR NEW.rowid<={_HIGHWATER}\n'
    "        BEGIN SELECT RAISE(ABORT,'Closed attendance fact ledger'); END"
)
_REVIEWED = ' OR '.join('(name IS ? AND sql IS ?)' for _ in _GUARDS)
_UNREVIEWED = (
    "SELECT 1 FROM main.sqlite_schema WHERE type='trigger' "
    f"AND NOT (tbl_name IS ? AND ({_REVIEWED})) LIMIT 1"
)
_REVIEWED_ARGS = (_LEDGER, *(value for pair in _GUARDS.items() for value in pair))


def install_closed_attendance_guards(db):
    """Install the existing ledger protections inside the archive binding transaction."""
    if not db.in_transaction:
        raise RuntimeError('Archive binding transaction required')
    for sql in _GUARDS.values():
        db.execute(sql)


def has_unreviewed_trigger(db, *, include_temp=False):
    # Exempt only the tested main-schema guard definitions, never triggers by name alone.
    if db.execute(_UNREVIEWED, _REVIEWED_ARGS).fetchone() is not None:
        return True
    return include_temp and db.execute("SELECT 1 FROM sqlite_temp_master WHERE type='trigger' LIMIT 1").fetchone() is not None
