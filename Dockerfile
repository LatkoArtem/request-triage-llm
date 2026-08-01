FROM python:3.12-slim

WORKDIR /app

# Окремим шаром, щоб кеш залежностей не інвалідувався від кожної правки коду.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py input_requests.csv ./

# output/ монтується томом (див. README), інакше результат помре разом з контейнером.
ENTRYPOINT ["python", "main.py"]
