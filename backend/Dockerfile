# Multi-stage: build the React app, then run Django (which serves the SPA + API on one origin).
# Build from the repository root:  docker build -f backend/Dockerfile -t trdomode .

FROM node:20-alpine AS frontend
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY index.html tsconfig.json vite.config.ts tailwind.config.js postcss.config.js ./
COPY public ./public
COPY src ./src
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 FRONTEND_DIST=/app/dist
WORKDIR /app/backend
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ .
COPY --from=frontend /app/dist /app/dist
RUN DJANGO_DEBUG=true python manage.py collectstatic --noinput
RUN useradd --create-home trdomode && chown -R trdomode /app
USER trdomode
EXPOSE 8000
CMD ["sh", "-c", "python manage.py migrate --noinput && gunicorn trdomode.wsgi:application --bind 0.0.0.0:8000 --workers ${WEB_WORKERS:-3} --timeout 60 --access-logfile -"]
