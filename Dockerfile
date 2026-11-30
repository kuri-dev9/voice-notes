FROM python:3.11-slim

# 오디오 변환/전사/화자 분리는 호스트의 추론 워커가 하므로 ffmpeg·torch 등은 필요 없다.
WORKDIR /app

COPY server/requirements.txt server/requirements.txt
RUN pip install --no-cache-dir -r server/requirements.txt

COPY server server
COPY public public

EXPOSE 8000
CMD ["uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8000"]
