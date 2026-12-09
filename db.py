import os

import psycopg
from psycopg.conninfo import make_conninfo


def connect(user_var, password_var):
    """Connect as a limited role. The variable names say which role."""
    conninfo = make_conninfo(
        host=os.environ["POSTGRES_HOST"],
        port=os.environ["POSTGRES_PORT"],
        dbname=os.environ["POSTGRES_DB"],
        user=os.environ[user_var],
        password=os.environ[password_var],
    )
    return psycopg.connect(conninfo)
