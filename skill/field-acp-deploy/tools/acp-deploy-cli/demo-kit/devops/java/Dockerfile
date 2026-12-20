ARG BASE
FROM ${BASE}
ARG COMMIT
ENV GIT_COMMIT=${COMMIT}
COPY target/app.jar /app.jar
USER 10001
EXPOSE 8080
ENTRYPOINT ["java","-XX:MaxRAMPercentage=65","-jar","/app.jar"]
