# KCD 竞品对比器 —— 单容器 Python 服务
# 构建方式（在 KCD-TK3D 根目录执行，构建上下文为根目录）：
#   docker build -f competitor/Dockerfile -t kcd-competitor .
# 本地运行：
#   docker run --rm -p 8100:8100 kcd-competitor
# 平台部署时会通过 PORT 环境变量动态指定端口，server.py 已自动读取。

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# 先单独安装依赖，便于利用 Docker 层缓存
COPY competitor/requirements.txt /app/competitor/requirements.txt
RUN pip install --no-cache-dir -r /app/competitor/requirements.txt

# 应用代码 + KCD 产品图。容器内复刻本地 KCD-TK3D 两层结构，
# 使 core.py 的 KCD_ROOT 与 server.py 的 /assets 路由均能正确解析。
COPY competitor/ /app/competitor/
COPY assets/products/ /app/assets/products/

EXPOSE 8100

# server.py 默认监听 0.0.0.0，端口默认 8100，可被环境变量 HOST/PORT 覆盖
CMD ["python", "competitor/server.py"]
