FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd -u 10001 -m referral
COPY . .
USER referral
CMD ["uvicorn","service:app","--host","0.0.0.0","--port","8100","--no-access-log"]

