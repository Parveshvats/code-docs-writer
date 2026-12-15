import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver
from app.config.settings import WORKSPACE_ROOT


def create_checkpointer():
    connection = sqlite3.connect(
        str(WORKSPACE_ROOT / "checkpoints.sqlite"),
        check_same_thread=False,
    )
    return SqliteSaver(connection)
