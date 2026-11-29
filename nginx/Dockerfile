FROM node:22-alpine AS frontend-build
WORKDIR /frontend
COPY frontend/package*.json ./
RUN npm install
COPY frontend ./
COPY tests/formula_cases.json /tests/formula_cases.json
COPY app/static/js/formula_format.js app/static/js/trends.js /app/static/js/
RUN npm test && npm run build

FROM nginx:1.27
COPY nginx/default.conf /etc/nginx/conf.d/default.conf
COPY app/static /static
COPY --from=frontend-build /frontend/dist /static/data-editor
