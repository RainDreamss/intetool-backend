# run.py 该启动方式只用作测试运行，建议使用最新的方式启动
# sudo ../.venv/bin/python -m flask --app Main.py run --host=<监听地址> --port=80 --debug

from app import create_app
import os

app = create_app(config_name=os.getenv('FLASK_CONFIG', 'default'))

if __name__ == '__main__':
    # 特殊日志设置、信号处理等
    app.run(
        host='0.0.0.0',
        port=int(os.getenv('PORT', 5000)),
        debug=True,
        use_reloader=False,  # 某些环境下禁用 reloader
        threaded=True
    )


