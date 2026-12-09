FROM python:3.12-slim

WORKDIR /app

# scikit-learn / scipy 在執行期需要 OpenMP runtime（slim 映像預設沒有，缺了會在 import 時崩潰）
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# 先裝相依，善用 Docker 快取
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 複製程式、資料與前端地圖 UI
COPY app ./app
COPY data ./data
COPY web ./web

# 預設以離線查表模式啟動（不載入大模型）
ENV DATA_DIR=/app/data \
    PREDICTIONS_CSV=/app/data/intersection_risk_predictions.csv \
    METADATA_JSON=/app/data/model_metadata.json \
    RAIN_SENSITIVITY_CSV=/app/data/rain_sensitivity.csv \
    MODEL_LIVE_INFERENCE=0 \
    PORT=8000

EXPOSE 8000

# 綁定平台提供的 $PORT（Render 等容器平台會注入；本機未設則用 8000）
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
