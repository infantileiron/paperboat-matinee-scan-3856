FROM python:3.11.2-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
COPY requirements.txt .
RUN python -c "from sys import version_info; assert version_info[:3] == (3, 11, 2)" \
    && python -m pip install --no-cache-dir -r requirements.txt
COPY src ./src
COPY scripts ./scripts
RUN useradd --uid 10001 --no-create-home app
USER app
CMD ["uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]
