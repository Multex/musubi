package io.github.multex.musubi;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.io.OutputStream;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

public class UpdaterTest {
    private static final String FALLBACK = "https://example.com/fallback";

    private interface Action {
        void run() throws Exception;
    }

    private static void check(boolean ok, String what) {
        if (!ok) throw new AssertionError(what);
    }

    private static void throwsA(Class<? extends Throwable> type, Action action, String what) {
        try {
            action.run();
        } catch (Throwable ex) {
            check(type.isInstance(ex), what + " threw " + ex);
            return;
        }
        throw new AssertionError(what + " did not throw");
    }

    private static void rejectsFeed(String json, String what) {
        throwsA(IllegalArgumentException.class, () -> Updater.parseFeed(json, "android", FALLBACK), what);
    }

    private static String feed(String version) {
        return "{\"android\":{\"version\":\"" + version + "\"}}";
    }

    private static String nested(int depth) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < depth; i++) sb.append('[');
        for (int i = 0; i < depth; i++) sb.append(']');
        return sb.toString();
    }

    private static void versions() {
        check(Updater.parseVersion("0.11.0") != null, "plain");
        check(Updater.parseVersion("v0.11.0") != null && Updater.parseVersion("V0.11.0") != null, "v prefix");
        check(Updater.parseVersion(" 0.11 ") != null, "two segments and whitespace");
        check(Updater.parseVersion("0.11.0-beta.1") != null, "prerelease");
        check(Updater.parseVersion("0.10.1-win-beta.1") != null, "dash inside prerelease text");
        for (String bad : new String[] {null, "", "1", "v", "1.", ".1", "1..2", "1.2.", "a.b", "1.2-", "1.2-.x", "1.2-a..b",
                "1.2-a_b", "1.2.3 4", "1\u00b2.3", "\u0661.2", "\uff11.2", "1.2\u00e9", "-1.2"}) {
            check(Updater.parseVersion(bad) == null, "rejects " + bad);
        }

        check(Updater.isNewer("0.11.0", "0.10.2"), "minor bump");
        check(!Updater.isNewer("0.10.2", "0.10.2"), "equal is not newer");
        check(!Updater.isNewer("0.10.1", "0.10.2"), "older is not newer");
        check(Updater.isNewer("0.11", "0.10.9"), "0.11 beats 0.10.9");
        check(!Updater.isNewer("0.11", "0.11.0") && !Updater.isNewer("0.11.0", "0.11"), "zero padding is equal");
        check(Updater.isNewer("0.11.1", "0.11"), "padded core still loses to a patch");
        check(Updater.isNewer("v0.12.0", "0.11.0"), "prefix ignored");
        check(Updater.isNewer("1.0.0", "0.99.99"), "major bump");
        check(Updater.isNewer("0.100.0", "0.99.0"), "numeric, not lexical");
        check(Updater.isNewer("0.11.0", "0.11.0-beta.1"), "stable beats prerelease");
        check(!Updater.isNewer("0.11.0-beta.1", "0.11.0"), "prerelease loses to stable");
        check(Updater.isNewer("0.11.0-beta.2", "0.11.0-beta.1"), "later beta");
        check(Updater.isNewer("0.11.0-beta.10", "0.11.0-beta.2"), "numeric prerelease segments");
        check(Updater.isNewer("0.11.0-beta", "0.11.0-alpha"), "text prerelease segments");
        check(Updater.isNewer("0.11.0-beta.1", "0.11.0-beta"), "longer prerelease wins");
        check(Updater.isNewer("0.11.0-rc", "0.11.0-9"), "words sort after numbers");
        check(Updater.isNewer("0.11.1-alpha", "0.11.0"), "core wins over prerelease");
        check(!Updater.isNewer("junk", "0.10.2") && !Updater.isNewer("0.11.0", "junk"), "broken is never newer");
        check(!Updater.isNewer(null, "0.10.2") && !Updater.isNewer("0.11.0", null), "null is never newer");
        check(Updater.isNewer("99999999999999999999.0", "1.0"), "huge numbers do not overflow");
    }

    private static void urls() {
        check(Updater.safeDownloadUrl("https://github.com/x/y", FALLBACK).equals("https://github.com/x/y"), "https passes");
        check(Updater.safeDownloadUrl("  https://github.com/x  ", FALLBACK).equals("https://github.com/x"), "trimmed");
        check(Updater.safeDownloadUrl("HTTPS://GitHub.com/x", FALLBACK).equals("HTTPS://GitHub.com/x"), "scheme case");
        for (String bad : new String[] {null, "", "http://github.com/x", "https://user@/x", "https://:443/x", "https:///no-host",
                "https://", "http://", "javascript:alert(1)", "ftp://h/x", "market://details?id=x", "https://bad host/x",
                "//github.com/x", "https://github.com@evil.com/x", "https://user:pass@example.com/x"}) {
            check(Updater.safeDownloadUrl(bad, FALLBACK).equals(FALLBACK), "falls back for " + bad);
        }

        check(Updater.isAllowedFeedUrl("https://musubi.ruginit.com/updates.json", false), "https");
        check(Updater.isAllowedFeedUrl("https://musubi.ruginit.com/updates.json", true), "https, local allowed");
        check(Updater.isAllowedFeedUrl("http://127.0.0.1:8000/u.json", true), "local ip http");
        check(Updater.isAllowedFeedUrl("http://localhost/u.json", true), "localhost http");
        check(Updater.isAllowedFeedUrl("http://LOCALHOST/u.json", true), "localhost case");
        check(Updater.isAllowedFeedUrl("http://[::1]:8000/u.json", true), "ipv6 loopback http");
        check(!Updater.isAllowedFeedUrl("http://evil.example/u.json", true), "remote http");
        check(!Updater.isAllowedFeedUrl("http://127.0.0.1.evil.example/u.json", true), "lookalike host");
        check(!Updater.isAllowedFeedUrl("http://127.0.0.1@evil.example/u.json", true), "userinfo trick");
        check(!Updater.isAllowedFeedUrl("https://github.com@evil.com/x", true), "https userinfo");
        check(!Updater.isAllowedFeedUrl("https://user:pass@example.com/x", true), "https user and password");
        check(!Updater.isAllowedFeedUrl("http://user@127.0.0.1:8000/updates.json", true), "local http userinfo");
        check(!Updater.isAllowedFeedUrl("http://127.0.0.1:8000/u.json", false), "local http refused when disallowed");
        check(!Updater.isAllowedFeedUrl("http://localhost/u.json", false), "localhost refused when disallowed");
        check(!Updater.isAllowedFeedUrl("https:///x", true), "https without host");
        check(!Updater.isAllowedFeedUrl("ftp://localhost/x", true), "other scheme");
        check(!Updater.isAllowedFeedUrl("not a url", true) && !Updater.isAllowedFeedUrl(null, true), "junk");

        check(!Updater.allowLocalHttpFor("https://musubi.ruginit.com/u.json"), "https start blocks local http");
        check(!Updater.allowLocalHttpFor("HTTPS://musubi.ruginit.com/u.json"), "https start, any case");
        check(Updater.allowLocalHttpFor("http://127.0.0.1:1/u.json"), "http start allows local http");
    }

    private static void feeds() throws Exception {
        String real = new String(Files.readAllBytes(Paths.get("../docs/updates.json")), StandardCharsets.UTF_8);
        Updater.Release android = Updater.parseFeed(real, "android", FALLBACK);
        check(Updater.parseVersion(android.version) != null && !android.version.startsWith("v"), "real android version");
        check(android.url.startsWith("https://github.com/"), "real android url " + android.url);
        check(!android.notes.isEmpty() && android.notes.size() <= 8, "real android notes come from the root");
        Updater.Release play = Updater.parseFeed(real, "play", FALLBACK);
        check(Updater.parseVersion(play.version) != null, "real play version");
        check(play.url.isEmpty(), "play never carries a link");
        check(play.notes.equals(android.notes), "play shares root notes");
        Updater.Release linux = Updater.parseFeed(real, "linux", FALLBACK);
        check(Updater.parseVersion(linux.version) != null, "real linux entry parses too");
        rejectsFeed(real.replace("\"android\"", "\"other\""), "missing channel");

        check(Updater.parseFeed(feed("v1.2.3"), "android", FALLBACK).version.equals("1.2.3"), "v stripped");
        check(Updater.parseFeed(feed(" V1.2.3 "), "android", FALLBACK).version.equals("1.2.3"), "V and spaces stripped");
        check(Updater.parseFeed(feed("1.2.3"), "android", FALLBACK).url.equals(FALLBACK), "no url uses the fallback");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"url\":\"http://x/y\"}}", "android", FALLBACK).url.equals(FALLBACK),
            "http url uses the fallback");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"url\":5}}", "android", FALLBACK).url.equals(FALLBACK),
            "non-string url uses the fallback");
        check(Updater.parseFeed("{\"play\":{\"version\":\"1.2\",\"url\":\"https://x/y\"}}", "play", FALLBACK).url.isEmpty(),
            "play ignores a url in the feed");
        check(Updater.parseFeed(feed("1.2"), "android", "").url.isEmpty(), "empty fallback stays empty (Play build)");

        // Entry notes win over root notes, even an empty list.
        List<String> entryNotes = Updater.parseFeed(
            "{\"android\":{\"version\":\"1.2\",\"notes\":[\"mine\"]},\"notes\":[\"root\"]}", "android", FALLBACK).notes;
        check(entryNotes.equals(Collections.singletonList("mine")), "entry notes win");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":[]},\"notes\":[\"root\"]}", "android", FALLBACK)
            .notes.isEmpty(), "empty entry notes hide root notes");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":null},\"notes\":[\"root\"]}", "android", FALLBACK)
            .notes.isEmpty(), "null entry notes hide root notes");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\"},\"notes\":[\"root\"]}", "android", FALLBACK)
            .notes.equals(Collections.singletonList("root")), "root notes when the entry has none");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":\" a \\r\\n\\n b\\rc\\n\"}}", "android", FALLBACK)
            .notes.equals(Arrays.asList("a", "b", "c")), "string notes split and trimmed");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":[1,null,\"  \",\"ok\",{}]}}", "android", FALLBACK)
            .notes.equals(Collections.singletonList("ok")), "non-strings and blanks dropped");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":7}}", "android", FALLBACK).notes.isEmpty(),
            "number notes ignored");

        StringBuilder many = new StringBuilder("{\"android\":{\"version\":\"1.2\",\"notes\":[");
        for (int i = 0; i < 12; i++) many.append(i > 0 ? "," : "").append("\"line ").append(i).append('"');
        many.append("]}}");
        Updater.Release capped = Updater.parseFeed(many.toString(), "android", FALLBACK);
        check(capped.notes.size() == 8 && capped.notes.get(7).equals("line 7"), "8 lines max");
        StringBuilder longLine = new StringBuilder();
        for (int i = 0; i < 500; i++) longLine.append('x');
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":[\"" + longLine + "\"]}}", "android", FALLBACK)
            .notes.get(0).length() == 200, "200 chars max");
        StringBuilder emoji = new StringBuilder();
        for (int i = 0; i < 199; i++) emoji.append('x');
        emoji.append("\\ud83d\\ude00tail");
        String cut = Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":[\"" + emoji + "\"]}}", "android", FALLBACK)
            .notes.get(0);
        check(cut.length() == 199, "a surrogate pair is not cut in half");

        // JSON strings.
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":[\"q\\\" b\\\\ s\\/ \\b\\f\\n\\r\\t \\u00e9 \\u0041\"]}}",
            "android", FALLBACK).notes.get(0).equals("q\" b\\ s/ \b\f\n\r\t \u00e9 A".trim()), "escapes decode");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":[\"\\ud83d\\ude00 ok\"]}}", "android", FALLBACK)
            .notes.get(0).equals("\ud83d\ude00 ok"), "surrogate pair escapes");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"notes\":[\"caf\u00e9 \u65e5\u672c\"]}}", "android", FALLBACK)
            .notes.get(0).equals("caf\u00e9 \u65e5\u672c"), "raw unicode");
        check(Updater.parseFeed(" \n\t{\"android\" : { \"version\" : \"1.2\" , \"n\": [1, -2.5e+3, 0, true, false, null, {}] } }\r\n",
            "android", FALLBACK).version.equals("1.2"), "whitespace, numbers and literals");
        check(Updater.parseFeed("{\"android\":{\"version\":\"1.0\",\"version\":\"1.2\"}}", "android", FALLBACK).version.equals("1.2"),
            "last duplicate key wins");

        rejectsFeed(null, "null body");
        rejectsFeed("", "empty body");
        rejectsFeed("[]", "array root");
        rejectsFeed("\"text\"", "string root");
        rejectsFeed("{}", "no entry");
        rejectsFeed("{\"android\":[]}", "entry is not an object");
        rejectsFeed("{\"android\":{}}", "no version");
        rejectsFeed("{\"android\":{\"version\":5}}", "numeric version");
        rejectsFeed("{\"android\":{\"version\":\"junk\"}}", "junk version");
        rejectsFeed("{\"android\":{\"version\":\"1\"}}", "one segment version");
        rejectsFeed(feed("1.2") + " x", "trailing garbage");
        rejectsFeed(feed("1.2") + "{}", "trailing object");
        rejectsFeed(feed("1.2").substring(0, 20), "truncated");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",}}", "trailing comma in object");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":[1,]}}", "trailing comma in array");
        rejectsFeed("{'android':{}}", "single quotes");
        rejectsFeed("{android:{}}", "bare key");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":01}}", "leading zero");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":1.}}", "bare dot");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":+1}}", "plus sign");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":NaN}}", "NaN");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":tru}}", "bad literal");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":\"a\tb\"}}", "raw tab in string");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":\"\\x\"}}", "bad escape");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":\"\\u12\"}}", "short unicode escape");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":\"\\u12g4\"}}", "non-hex unicode escape");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":\"\\u\uff11\uff12\uff13\uff14\"}}", "fullwidth unicode escape");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":\"open}}", "unterminated string");
        rejectsFeed("{\"android\":{\"version\":\"1.2\"", "unterminated object");
        rejectsFeed("{\"android\" \"x\"}", "missing colon");

        check(Updater.parseFeed("{\"android\":{\"version\":\"1.2\",\"n\":" + nested(14) + "}}", "android", FALLBACK).version.equals("1.2"),
            "depth 16 is fine (2 objects + 14 arrays)");
        rejectsFeed("{\"android\":{\"version\":\"1.2\",\"n\":" + nested(15) + "}}", "depth 17");
        rejectsFeed(nested(1000), "very deep arrays do not overflow the stack");
        StringBuilder deepObjects = new StringBuilder();
        for (int i = 0; i < 1000; i++) deepObjects.append("{\"a\":");
        rejectsFeed(deepObjects.toString(), "very deep objects");
    }

    // ---- fetchLatest against a real server on this machine ----

    private static volatile String lastUserAgent, lastAccept;

    private static void send(HttpExchange exchange, int code, byte[] body) throws IOException {
        exchange.sendResponseHeaders(code, body.length == 0 ? -1 : body.length);
        if (body.length > 0) {
            try (OutputStream out = exchange.getResponseBody()) {
                out.write(body);
            }
        }
        exchange.close();
    }

    private static void redirect(HttpExchange exchange, String location) throws IOException {
        exchange.getResponseHeaders().add("Location", location);
        send(exchange, 302, new byte[0]);
    }

    private static void handle(HttpExchange exchange) throws IOException {
        String path = exchange.getRequestURI().getPath();
        lastUserAgent = exchange.getRequestHeaders().getFirst("User-Agent");
        lastAccept = exchange.getRequestHeaders().getFirst("Accept");
        byte[] ok = ("{\"android\":{\"version\":\"0.12.0\",\"url\":\"https://example.com/r\"},\"notes\":[\"Hello\"]}")
            .getBytes(StandardCharsets.UTF_8);
        switch (path) {
            case "/ok": send(exchange, 200, ok); return;
            case "/404": send(exchange, 404, "nope".getBytes(StandardCharsets.UTF_8)); return;
            case "/500": send(exchange, 500, new byte[0]); return;
            case "/204": send(exchange, 204, new byte[0]); return;
            case "/big": {
                byte[] body = new byte[Updater.MAX_RESPONSE_BYTES + 1];
                Arrays.fill(body, (byte) ' ');
                System.arraycopy(ok, 0, body, 0, ok.length);
                send(exchange, 200, body);
                return;
            }
            case "/exact": {
                byte[] body = new byte[Updater.MAX_RESPONSE_BYTES];
                Arrays.fill(body, (byte) ' ');
                System.arraycopy(ok, 0, body, 0, ok.length);
                send(exchange, 200, body);
                return;
            }
            case "/badutf8": {
                byte[] head = "{\"android\":{\"version\":\"0.12.0\"},\"x\":\"".getBytes(StandardCharsets.UTF_8);
                byte[] body = Arrays.copyOf(head, head.length + 3);
                body[head.length] = (byte) 0xff;
                body[head.length + 1] = '"';
                body[head.length + 2] = '}';
                send(exchange, 200, body);
                return;
            }
            case "/notjson": send(exchange, 200, "<html>captive portal</html>".getBytes(StandardCharsets.UTF_8)); return;
            case "/evil": redirect(exchange, "http://evil.example/"); return;
            case "/loop": redirect(exchange, "/loop"); return;
            case "/nolocation": send(exchange, 302, new byte[0]); return;
            case "/rel": redirect(exchange, "ok"); return;
            case "/ftp": redirect(exchange, "ftp://127.0.0.1/x"); return;
            default:
                if (path.startsWith("/c/")) {
                    int left = Integer.parseInt(path.substring(3));
                    if (left == 0) send(exchange, 200, ok);
                    else redirect(exchange, "/c/" + (left - 1));
                    return;
                }
                send(exchange, 404, new byte[0]);
        }
    }

    private static void fetches() throws Exception {
        HttpServer server = HttpServer.create(new InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0);
        server.createContext("/", exchange -> {
            try {
                handle(exchange);
            } catch (Throwable ex) {
                ex.printStackTrace();
                exchange.close();
            }
        });
        server.start();
        try {
            String base = "http://127.0.0.1:" + server.getAddress().getPort();
            Updater.Release release = Updater.fetchLatest("android", base + "/ok", "9.9.9", FALLBACK);
            check(release.version.equals("0.12.0") && release.url.equals("https://example.com/r"), "valid feed");
            check(release.notes.equals(Collections.singletonList("Hello")), "valid feed notes");
            check("Musubi/9.9.9".equals(lastUserAgent), "user agent " + lastUserAgent);
            check("application/json".equals(lastAccept), "accept " + lastAccept);
            check(Updater.fetchLatest("android", base + "/exact", "1", FALLBACK).version.equals("0.12.0"), "exactly 64 KiB is fine");
            check(Updater.fetchLatest("android", base + "/rel", "1", FALLBACK).version.equals("0.12.0"), "relative redirect");
            check(Updater.fetchLatest("android", base + "/c/" + Updater.MAX_REDIRECTS, "1", FALLBACK).version.equals("0.12.0"),
                "5 redirects are followed");

            throwsA(IOException.class, () -> Updater.fetchLatest("android", base + "/404", "1", FALLBACK), "404");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", base + "/500", "1", FALLBACK), "500");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", base + "/204", "1", FALLBACK), "204 is not 200");
            throwsA(IllegalArgumentException.class, () -> Updater.fetchLatest("android", base + "/big", "1", FALLBACK), "over 64 KiB");
            throwsA(IllegalArgumentException.class, () -> Updater.fetchLatest("android", base + "/badutf8", "1", FALLBACK), "bad UTF-8");
            throwsA(IllegalArgumentException.class, () -> Updater.fetchLatest("android", base + "/notjson", "1", FALLBACK), "not JSON");
            throwsA(IllegalArgumentException.class, () -> Updater.fetchLatest("play", base + "/ok", "1", FALLBACK), "channel missing");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", base + "/evil", "1", FALLBACK), "redirect to remote http");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", base + "/ftp", "1", FALLBACK), "redirect to ftp");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", base + "/loop", "1", FALLBACK), "redirect loop");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", base + "/nolocation", "1", FALLBACK), "redirect without location");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", base + "/c/" + (Updater.MAX_REDIRECTS + 1), "1", FALLBACK),
                "6 redirects are too many");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", "http://evil.example/u.json", "1", FALLBACK),
                "remote http start is never opened");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", "ftp://127.0.0.1/u.json", "1", FALLBACK), "ftp start");
            throwsA(IOException.class, () -> Updater.fetchLatest("android", "http://127.0.0.1:1/u.json", "1", FALLBACK),
                "closed port is an IOException, not a hang");
        } finally {
            server.stop(0);
        }
    }

    private static void policy() {
        long day = Updater.CHECK_INTERVAL_MS;
        long now = 10 * day;
        for (boolean play : new boolean[] {false, true}) {
            check(Updater.channel(play).equals(play ? "play" : "android"), "channel " + play);
        }

        check(Updater.shouldAutoCheck(false, new Updater.State(0, null, null), now), "never checked");
        check(Updater.shouldAutoCheck(false, new Updater.State(-5, null, null), now), "negative time");
        check(!Updater.shouldAutoCheck(false, new Updater.State(now - 1, null, null), now), "just checked");
        check(!Updater.shouldAutoCheck(false, new Updater.State(now - day + 1, null, null), now), "a moment before a day");
        check(Updater.shouldAutoCheck(false, new Updater.State(now - day, null, null), now), "exactly a day");
        check(Updater.shouldAutoCheck(false, new Updater.State(now + 1, null, null), now), "saved time in the future");
        check(Updater.shouldAutoCheck(false, new Updater.State(now, null, null), now) == false, "same millisecond");
        check(!Updater.shouldAutoCheck(true, new Updater.State(0, null, null), now), "Play never auto checks");
        check(!Updater.shouldAutoCheck(true, new Updater.State(now - 5 * day, null, null), now), "Play never auto checks, old time");

        Updater.State fresh = new Updater.State(0, null, null);
        Updater.State dismissed = new Updater.State(0, "0.12.0", null);
        Updater.Release r12 = new Updater.Release("0.12.0", "https://example.com/r", Collections.<String>emptyList());
        Updater.Release r11 = new Updater.Release("0.11.0", "https://example.com/r", Collections.<String>emptyList());
        check(Updater.shouldNotify(false, r12, "0.11.0", fresh), "newer pops up");
        check(!Updater.shouldNotify(false, r12, "0.11.0", dismissed), "dismissed version stays quiet");
        check(Updater.shouldNotify(false, new Updater.Release("0.12.1", "", Collections.<String>emptyList()), "0.11.0", dismissed),
            "a newer one than the dismissed pops up again");
        check(!Updater.shouldNotify(false, r11, "0.11.0", fresh), "same version");
        check(!Updater.shouldNotify(false, r11, "0.12.0", fresh), "older version");
        check(!Updater.shouldNotify(true, r12, "0.11.0", fresh), "Play never notifies");

        Updater.State autoOff = new Updater.State(0, null, null, false);
        Updater.State autoOn = new Updater.State(0, null, null, true);
        check(!Updater.shouldAutoCheck(false, autoOff, now), "autoCheck=false skips auto check");
        check(Updater.shouldAutoCheck(false, autoOn, now), "autoCheck=true allows auto check");
        check(!Updater.shouldAutoCheck(true, autoOn, now), "Play skips auto check even when autoCheck=true");
        check(!Updater.shouldNotify(false, r12, "0.11.0", autoOff), "autoCheck=false suppresses auto popup");
        check(Updater.shouldNotify(false, r12, "0.11.0", autoOn), "autoCheck=true allows auto popup");
        check(!Updater.shouldNotify(true, r12, "0.11.0", autoOn), "Play suppresses auto popup even when autoCheck=true");

        List<String> notes = Updater.whatsNewNotes(false);
        List<String> playNotes = Updater.whatsNewNotes(true);
        check(notes.size() == 3 && playNotes.size() == 2, "note counts");
        check(notes.get(0).equals("Check for updates anytime in Settings.")
            && notes.get(1).equals("Get a one-time popup when a new version is out, or turn off automatic checks in Settings.")
            && notes.get(2).equals("See a summary of what changed after updating."), "github notes");
        check(playNotes.equals(Arrays.asList("Check for updates anytime in Settings.", "See a summary of what changed after updating.")),
            "play notes have no popup line");
        for (String line : notes) check(line.indexOf('\u2014') < 0, "no em dash");
        throwsA(UnsupportedOperationException.class, () -> notes.add("x"), "notes are read-only");

        for (boolean play : new boolean[] {false, true}) {
            List<String> shown = Updater.whatsNewNotes(play);
            check(!Updater.pendingWhatsNew("0.11.0", fresh, false, shown), "new install shows nothing");
            check(Updater.pendingWhatsNew("0.11.0", fresh, true, shown), "existing install without a seen version");
            check(Updater.pendingWhatsNew("0.11.0", new Updater.State(0, null, "0.10.2"), false, shown), "upgrade shows");
            check(!Updater.pendingWhatsNew("0.11.0", new Updater.State(0, null, "0.11.0"), true, shown), "same version again");
            check(!Updater.pendingWhatsNew("0.10.2", new Updater.State(0, null, "0.11.0"), true, shown), "downgrade shows nothing");
            check(!Updater.pendingWhatsNew("0.11.0", fresh, true, Collections.<String>emptyList()), "no notes, no card");
            check(!Updater.pendingWhatsNew("junk", fresh, true, shown), "unparseable current version");
            check(!Updater.pendingWhatsNew("", fresh, true, shown), "empty current version");
            check(!Updater.pendingWhatsNew("0.11.0", new Updater.State(0, null, "junk"), true, shown), "unparseable seen version");
        }
    }

    public static void main(String[] args) throws Exception {
        versions();
        urls();
        feeds();
        fetches();
        policy();
        System.out.println("UpdaterTest OK");
    }
}
