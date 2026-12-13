FROM python:3.12-slim
WORKDIR /app
COPY app.py index.html ./
ENV LISTEN_PORT=8080 HOSTROOT=/host/root PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["python3", "app.py"]
