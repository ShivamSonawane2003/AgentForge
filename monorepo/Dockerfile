FROM python:3.11-slim

WORKDIR /app

# copy requirements first (better caching)
COPY requirements.txt .

# RUN pip install --no-cache-dir -r requirements.txt
RUN pip install -r requirements.txt
# copy project files
COPY . .

EXPOSE 5001

CMD ["python", "app.py"]