from tortoise import Tortoise
from tortoise.exceptions import ConfigurationError

from ATRI.bot.statistics import model as statistics_model
from ATRI.database.migrate import apply_migrations, check_model_schema
from ATRI.dir import DB_DIR
from ATRI.log import log

# 临时的实现，寻求更好的方式！欢迎pr


data = {}


def add_database(name: str, model):
    if name not in data:
        data[name] = [model]
    else:
        data[name].append(model)


async def run():
    database = {"connections": {}, "apps": {}, "timezone": "Asia/Shanghai"}
    for d in data:
        database["connections"][d] = {
            "engine": "tortoise.backends.sqlite",
            "credentials": {
                "file_path": f"{DB_DIR}/{d}.sqlite3",
            },
        }
        database["apps"][d] = {
            "models": data[d],
            "default_connection": d,
        }
    await Tortoise.init(database)
    await Tortoise.generate_schemas()
    # generate_schemas 只建新表，旧表缺的列靠登记迁移补（S5）。
    await apply_migrations(tuple(data))
    for name, models in data.items():
        try:
            await check_model_schema(name, models)
        except Exception as e:
            # 自检只是提示，不能因为它挡住启动。
            log.debug(f"数据库结构自检失败：{e!r}")


async def init_database():
    from ATRI.auth import model as auth_model
    from ATRI.scheduler import model as scheduler_model

    add_database("ATRI", statistics_model)
    add_database("ATRI", scheduler_model)
    add_database("ATRI", auth_model)
    log.info(f"正在初始化{len(data)}个数据库...")
    await run()
    log.success("数据库初始化完成")


async def close_database_connection():
    """关连接。startup 没跑过、或已经关过一次时静默跳过。"""
    log.info("正在关闭数据库连接...")
    try:
        await Tortoise.close_connections()
    except ConfigurationError:
        log.info("数据库未初始化，跳过关闭")
        return
    log.info("数据库成功关闭")
