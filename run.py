# run.py 该启动方式只用作测试运行，建议使用最新的方式启动
# sudo ../.venv/bin/python -m flask --app Main.py run --host=<监听地址> --port=80 --debug

from app import create_app

# profile 与监听地址均来自统一配置（settings.py：env > .env > 默认值）；
# systemd/gunicorn 入口用 unit 的 --bind ${SERVER_HOST}:${SERVER_PORT}，与本文件同源
app = create_app()

if __name__ == '__main__':
    # 特殊日志处理、信号处理等
    app.run(
        host=app.config['SERVER_HOST'],
        port=int(app.config['SERVER_PORT']),
        debug=app.config['DEBUG'],
        use_reloader=False,  # 某些环境下禁用 reloader
        threaded=True
    )
