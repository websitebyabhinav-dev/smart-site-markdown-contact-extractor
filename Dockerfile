FROM apify/actor-python-playwright:3.11

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /usr/src/app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=0 playwright install chromium

COPY . .
CMD ["python3", "-u", "src/main.py"]
