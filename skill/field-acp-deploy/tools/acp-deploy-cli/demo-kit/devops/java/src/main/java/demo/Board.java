package demo;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.InputStream;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.Objects;
import java.util.concurrent.atomic.AtomicLong;

public final class Board {
    private static final String VERSION = "1.0.0";
    private static final AtomicLong HITS = new AtomicLong();

    private Board() {}

    static String revision(String sha) {
        return sha != null && sha.matches("[0-9a-f]{40}") ? sha : "local";
    }

    private static void respond(HttpExchange exchange, String type, String body) throws IOException {
        byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", type + "; charset=utf-8");
        exchange.getResponseHeaders().set("Cache-Control", "no-store");
        exchange.sendResponseHeaders(200, bytes.length);
        try (var stream = exchange.getResponseBody()) {
            stream.write(bytes);
        }
    }

    public static void main(String[] args) throws IOException {
        String html;
        try (InputStream in = Objects.requireNonNull(Board.class.getResourceAsStream("/index.html"))) {
            html = new String(in.readAllBytes(), StandardCharsets.UTF_8);
        }
        String commit = revision(System.getenv("GIT_COMMIT"));
        HttpServer server = HttpServer.create(new InetSocketAddress(8080), 16);
        server.createContext("/", e -> respond(e, "text/html", html));
        server.createContext("/healthz", e -> respond(e, "text/plain", "ok"));
        server.createContext("/version", e -> respond(e, "application/json",
            "{\"version\":\"" + VERSION + "\",\"commit\":\"" + commit + "\"}"));
        server.createContext("/api/hello", e -> respond(e, "application/json",
            "{\"message\":\"来自 Java 的问候\",\"count\":" + HITS.incrementAndGet() + "}"));
        server.start();
    }
}
