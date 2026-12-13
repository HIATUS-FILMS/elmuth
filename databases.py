# This manages elmuth databases

import os
import sqlite3

from bcolors import console_log
from config import config_soft


def init_db():
    config = config_soft()

    os.makedirs("databases", exist_ok=True)
    auth_path = config["db"]["auth_path"]
    authdb = sqlite3.connect(auth_path)
    console_log("INFO", "The database was successfully loaded")

    try:
        with authdb:
            cursor_auth = authdb.cursor()
            cursor_auth.execute(
                """CREATE TABLE IF NOT EXISTS el_ffplayout (
                    username TEXT,
                    password TEXT
                );"""
            )
            cursor_auth.execute(
                """CREATE TABLE IF NOT EXISTS el_credentials (
                    id_client INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT,
                    password TEXT
                );"""
            )
    except Exception as e:
        console_log("ERROR", f"An error occured while creating the table:{e}")
    finally:
        authdb.close()


def db_connect():
    config = config_soft()
    auth_path = config["db"]["auth_path"]
    os.makedirs(os.path.dirname(auth_path), exist_ok=True)
    conn = sqlite3.connect(auth_path)
    conn.row_factory = sqlite3.Row
    return conn