FROM python:3.11-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY common.py server.py ./
EXPOSE 5000
CMD ["python3", "server.py", "0.0.0.0", "5000"]
