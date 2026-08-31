FROM node:22-alpine AS build
ARG NPM_REGISTRY=https://registry.npmjs.org/
ARG NPM_STRICT_SSL=false
WORKDIR /app
COPY package.json tsconfig.json tsconfig.node.json vite.config.ts index.html ./
COPY src ./src
RUN npm config set registry "${NPM_REGISTRY}" \
    && npm config set strict-ssl "${NPM_STRICT_SSL}" \
    && npm install --no-audit --no-fund \
    && npm run build
FROM nginx:1.27-alpine
COPY nginx/default.conf /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 80
