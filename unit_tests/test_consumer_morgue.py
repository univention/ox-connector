# SPDX-License-Identifier: AGPL-3.0-only
# SPDX-FileCopyrightText: 2026 Univention GmbH

"""
Tests that the standalone consumer clears morgue entries of an object once a
later task for the same object is processed successfully.
"""

import json
import os

import pytest

os.environ.setdefault("OX_CONNECTOR_DB", "sqlite://")

from univention.ox.provisioning import db as db_module  # noqa: E402
from univention.ox.provisioning.db import (  # noqa: E402
    Base,
    DBSession,
    Dead,
    Old,
    Task,
)

# Deliberately contains "_", which SQL LIKE treats as a wildcard: the cleanup
# must not hit the unrelated object "userX1".
OBJ_ID = "user_1"
OTHER_OBJ_ID = "userX1"
DN = "uid=test,cn=users,dc=example,dc=test"
ATTRS = {"username": "test", "isOxUser": "OK", "oxContext": "10"}


@pytest.fixture
def db():
    Base.metadata.create_all(db_module.engine)
    session = DBSession()
    yield session
    session.rollback()
    session.close()
    Base.metadata.drop_all(db_module.engine)


@pytest.fixture
def consumer(mocker):
    import consumer

    run = mocker.patch.object(consumer, "run")
    return consumer.OXConsumer(settings=consumer.OXConsumerSettings()), run


def _dead(obj_id):
    return Dead(
        obj_id=obj_id,
        udm_module="users/user",
        dn=DN,
        attrs=json.dumps(ATTRS),
        error_msg="Traceback: earlier failure",
    )


def _morgue_obj_ids(db):
    return sorted(dead.obj_id for dead in db.query(Dead).all())


@pytest.mark.parametrize(
    "new_attrs",
    [
        pytest.param(None, id="delete"),
        pytest.param(dict(ATTRS, displayName="Changed"), id="modify"),
    ],
)
def test_successful_task_clears_morgue_of_object(db, consumer, new_attrs):
    ox_consumer, run = consumer
    db.store_old(OBJ_ID, "users/user", DN, ATTRS)
    db.add(_dead(OBJ_ID))
    db.add(_dead(OBJ_ID))
    db.add(_dead(OTHER_OBJ_ID))
    db.enqueue_task(OBJ_ID, "users/user", DN, new_attrs)
    db.commit()

    ox_consumer._process_all_tasks_with_db(db, stop_on_error=False)

    run.assert_called_once()
    assert run.call_args.args[0].was_deleted() is (new_attrs is None)
    assert _morgue_obj_ids(db) == [OTHER_OBJ_ID]
    assert db.query(Task).count() == 0


def test_successful_delete_removes_old_entry(db, consumer):
    ox_consumer, _ = consumer
    db.store_old(OBJ_ID, "users/user", DN, ATTRS)
    db.add(_dead(OBJ_ID))
    db.enqueue_task(OBJ_ID, "users/user", DN, None)
    db.commit()

    ox_consumer._process_all_tasks_with_db(db, stop_on_error=False)

    assert db.query(Old).filter_by(obj_id=OBJ_ID).count() == 0


def test_failed_delete_keeps_morgue_entries(db, consumer):
    ox_consumer, run = consumer
    run.side_effect = RuntimeError("OX said no")
    db.store_old(OBJ_ID, "users/user", DN, ATTRS)
    db.add(_dead(OBJ_ID))
    db.enqueue_task(OBJ_ID, "users/user", DN, None)
    db.commit()

    ox_consumer._process_all_tasks_with_db(db, stop_on_error=False)

    # The earlier entry stays and the new failure is added on top.
    assert _morgue_obj_ids(db) == [OBJ_ID, OBJ_ID]
    assert db.query(Old).filter_by(obj_id=OBJ_ID).count() == 1
