from contextlib import contextmanager
from sqlite3 import Connection, connect

from ATRI.database.db import DB_DIR


class Cursor:
    def __init__(self, conn: Connection, table_name: str):
        self.conn = conn
        self.cursor = conn.cursor()
        self.table_name = table_name

    def insert(
        self,
        content: str | tuple | list | dict,
        value: str | tuple | list | None = None,
    ):
        if isinstance(content, dict):
            contents = ", ".join(content.keys())
            values = tuple(content.values())
            placeholder = ", ".join("?" for _ in values)
            self.cursor.execute(
                f"INSERT INTO {self.table_name} ({contents}) VALUES ({placeholder})",
                values,
            )
            return self.cursor.lastrowid
        else:
            if isinstance(content, str):
                pass
            elif isinstance(content, tuple | list):
                content = ", ".join(content)
            else:
                raise TypeError
            if isinstance(value, str):
                self.cursor.execute(
                    f"INSERT INTO {self.table_name} ({content}) VALUES ({value})"
                )
            elif isinstance(value, tuple | list):
                placeholder = ", ".join("?" for _ in value)
                self.cursor.execute(
                    f"INSERT INTO {self.table_name} ({content}) VALUES ({placeholder})",
                    value,
                )
            else:
                raise TypeError
            return self.cursor.lastrowid
        return None

    def update(
        self, content: str | tuple | list | dict, req: str | tuple | list | dict
    ):
        values = ()
        if isinstance(req, str):
            condition = req
        elif isinstance(req, tuple | list):
            condition = "AND ".join(f"{c} = ?" for c in req[0])
            values = req[1]
        elif isinstance(req, dict):
            condition = "AND ".join(f"{c} = ?" for c in req)
            values = tuple(req.values())
        else:
            raise TypeError
        if isinstance(content, str):
            pass
        elif isinstance(content, tuple | list):
            values = (*content[1], *values)
            content = ", ".join(f"{c} = ?" for c in content[0])
        elif isinstance(content, dict):
            values = (*content.values(), *values)
            content = ", ".join(f"{c} = ?" for c in content)
        else:
            raise TypeError
        if values:
            self.cursor.execute(
                f"UPDATE {self.table_name} SET {content} WHERE {condition}", values
            )
        else:
            self.cursor.execute(
                f"UPDATE {self.table_name} SET {content} WHERE {condition}"
            )

    def delete(self, req: str | tuple | list | dict):
        if isinstance(req, str):
            self.cursor.execute(f"DELETE FROM {self.table_name} WHERE {req}")
        elif isinstance(req, tuple | list | dict):
            if isinstance(req, dict):
                condition = req.keys()
                values = tuple(req.values())
            else:
                condition = req[0]
                values = req[1]
            self.cursor.execute(
                f"DELETE FROM {self.table_name} WHERE {', '.join(f'{c} = ?' for c in condition)}",
                values,
            )
        else:
            raise TypeError

    def execute(self, sql, args=None):
        result = self.cursor.execute(sql, args) if args else self.cursor.execute(sql)
        return result

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        if exc_type is None:
            self.conn.commit()
        self.cursor.close()
        return False


class DBTable:
    def __init__(self, connection: Connection, table_name: str):
        self._conn = connection
        self.table_name = table_name

    def get_cursor(self):
        """获取游标对象"""
        return Cursor(self._conn, self.table_name)

    def select_all(self, content="*"):
        """查询表中所有内容"""
        cursor = self._conn.cursor()
        result = cursor.execute(f"""SELECT {content} FROM {self.table_name}""")
        content = list(result)
        cursor.close()
        return content

    def select(self, content: str, req: str | tuple | list | dict):
        cursor = self._conn.cursor()
        if isinstance(req, str):
            result = cursor.execute(
                f"SELECT {content} FROM {self.table_name} WHERE {req}"
            )
        elif isinstance(req, tuple | list | dict):
            if isinstance(req, dict):
                condition = req.keys()
                values = tuple(req.values())
            else:
                condition = req[0]
                values = req[1]
            result = cursor.execute(
                f"SELECT {content} FROM {self.table_name} WHERE {' AND '.join(f'{c} = ?' for c in condition)}",
                values,
            )
        else:
            raise TypeError
        content = list(result)
        cursor.close()
        return content

    def insert(
        self,
        content: str | tuple | list | dict,
        value: str | tuple | list | None = None,
    ):
        with self.get_cursor() as cursor:
            return cursor.insert(content, value)

    def update(
        self, content: str | tuple | list | dict, req: str | tuple | list | dict
    ):
        with self.get_cursor() as cursor:
            cursor.update(content, req)

    def delete(self, req: str | tuple | list | dict) -> int:
        with self.get_cursor() as cursor:
            cursor.delete(req)
            return cursor.cursor.rowcount


class DataBase:
    def __init__(self, database_name: str):
        self._connection = connect(f"{DB_DIR}/{database_name}")
        self._table_list = []
        cursor = self._connection.cursor()
        cursor.execute(
            "CREATE TABLE IF NOT EXISTS TABLEVERSION ( TABLENAME TEXT, VERSION INTEGER );"
        )
        self._connection.commit()
        cursor.close()

    def get_table(
        self, table_name: str, table_content: str, table_version: int, update_dp=None
    ) -> DBTable:
        """获取表，如果不存在则创建，并检查版本号，版本号不同时调用 update_dp 更新表结构"""
        if table_name in self._table_list:
            raise ValueError(f"表 {table_name} 已经存在")
        self._table_list.append(table_name)
        cursor = self._connection.cursor()
        cursor.execute(
            f"""CREATE TABLE IF NOT EXISTS {table_name} ( {table_content} );"""
        )
        self._connection.commit()
        cursor.execute(
            f"SELECT VERSION FROM TABLEVERSION WHERE TABLENAME = '{table_name}'"
        )
        result = list(cursor)
        if len(result) > 0:
            now_version = result[0][0]
            if now_version != table_version:
                if update_dp is not None:
                    update_dp(self._connection, now_version)
                cursor.execute(
                    f"UPDATE TABLEVERSION SET VERSION = {table_version} WHERE TABLENAME = '{table_name}'"
                )
                self._connection.commit()
        else:
            cursor.execute(
                f"INSERT INTO TABLEVERSION (TABLENAME, VERSION) VALUES ('{table_name}', {table_version})"
            )
            self._connection.commit()
        cursor.close()
        return DBTable(self._connection, table_name)

    @contextmanager
    def transaction(self):
        """主表、副表、索引一起写的事务；任一失败整批回滚。

        直接返回游标，调用方用 ``execute`` 写原始 SQL。不要在这个上下文里
        再调用 ``DBTable.insert/update/delete``——它们会各自提交，破坏原子性。
        """
        cursor = self._connection.cursor()
        try:
            self._connection.execute("BEGIN IMMEDIATE")
            yield cursor
            self._connection.commit()
        except BaseException:
            self._connection.rollback()
            raise
        finally:
            cursor.close()

    def get_exist_table(self, table_name: str) -> DBTable:
        """获取已存在的表"""
        return DBTable(self._connection, table_name)

    def disconnect(self):
        """关闭数据库连接"""
        self._connection.close()
