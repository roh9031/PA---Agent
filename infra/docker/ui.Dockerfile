# The nurse review UI, built for production. The browser calls the API, so NEXT_PUBLIC_API_URL is
# the address the browser sees (baked in at build time), not a container name.
FROM node:24-slim
WORKDIR /ui
COPY ui/package.json ui/package-lock.json ./
RUN npm ci
COPY ui/ ./
ARG NEXT_PUBLIC_API_URL=http://localhost:8000
ENV NEXT_PUBLIC_API_URL=$NEXT_PUBLIC_API_URL NEXT_TELEMETRY_DISABLED=1
RUN npm run build
EXPOSE 3000
CMD ["npm", "start"]
