"""Clean the professor names that the Jupiter/Janus crawler saved before the
fix in `clean_strings`: empty names (""), names with spaces around them and
repeated names, in `class.professors` and `subject.professors`.

The crawler no longer saves these (see `server/utils/common_utils.py`), so this
only fixes old data. Each list goes through the same `clean_strings` the
crawler uses now: stripped, without empty or repeated names, in the original
order. A list that ends up empty stays empty (`{}`).

Dry run by default: prints what would change and rolls back. Pass `--apply` to
save. It runs in a single transaction, so a failure changes nothing.

Usage (inside the backend container, with the target database configured in
the environment, the same way the server is):
    poetry run python scripts/clean_professor_names.py            # dry run
    poetry run python scripts/clean_professor_names.py --apply    # saves
"""

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from sqlmodel import Session, col, select, update  # noqa: E402

from server.db import engine  # noqa: E402
from server.models.database.class_db_model import Class  # noqa: E402
from server.models.database.subject_db_model import Subject  # noqa: E402
from server.utils.common_utils import clean_strings  # noqa: E402

EXAMPLES = 5


def clean_table(session: Session, model: type[Class] | type[Subject]) -> int:
    rows = session.exec(select(model.id, model.professors)).all()
    changed = [
        (id, professors, clean_strings(professors))
        for id, professors in rows
        if professors != clean_strings(professors)
    ]
    for id, _, cleaned in changed:
        session.exec(
            update(model).where(col(model.id) == id).values(professors=cleaned)
        )  # type: ignore[call-overload]

    print(f"{model.__tablename__}: {len(changed)} de {len(rows)} linhas a limpar")
    for id, before, after in changed[:EXAMPLES]:
        print(f"  id={id}: {before!r} -> {after!r}")
    if len(changed) > EXAMPLES:
        print(f"  ... e mais {len(changed) - EXAMPLES}")
    return len(changed)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply", action="store_true", help="grava as mudanças (sem isso, só simula)"
    )
    args = parser.parse_args()

    with Session(engine) as session:
        total = clean_table(session, Class) + clean_table(session, Subject)
        if args.apply:
            session.commit()
            print(f"Gravado: {total} linhas limpas.")
        else:
            session.rollback()
            print(f"Simulação: {total} linhas seriam limpas. Use --apply para gravar.")


if __name__ == "__main__":
    main()
