package io.github.multex.musubi;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.math.BigInteger;
import java.net.HttpURLConnection;
import java.net.URI;
import java.net.URISyntaxException;
import java.net.URL;
import java.nio.ByteBuffer;
import java.nio.charset.CharacterCodingException;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Update checks for the phone app, the same rules as desktop/update.py.
 *
 * JDK only, so the unit tests run on a plain JVM (android.jar's org.json is a stub there). The GitHub
 * releases link comes in from the caller, which keeps it out of the Google Play build entirely.
 */
final class Updater {
    static final String UPDATES_URL = "https://musubi.ruginit.com/updates.json";
    static final String PLAY_MARKET_URI = "market://details?id=io.github.multex.musubi";
    static final String PLAY_WEB_URL = "https://play.google.com/store/apps/details?id=io.github.multex.musubi";
    static final long CHECK_INTERVAL_MS = 24L * 60 * 60 * 1000;
    static final int FETCH_TIMEOUT_MS = 6000;
    // A feed this small has no excuse to be bigger, so a huge body means something else answered.
    static final int MAX_RESPONSE_BYTES = 64 * 1024;
    static final int MAX_REDIRECTS = 5;
    private static final int MAX_JSON_DEPTH = 16;
    private static final int MAX_NOTES = 8;
    private static final int MAX_NOTE_CHARS = 200;

    private Updater() {}

    static final class Release {
        final String version;
        final String url;
        final List<String> notes;

        Release(String version, String url, List<String> notes) {
            this.version = version;
            this.url = url;
            this.notes = notes;
        }
    }

    /** What the app remembers between launches; null versions mean "never". */
    static final class State {
        final long lastCheckMs;
        final String dismissedVersion;
        final String lastSeenVersion;
        final boolean autoCheck;

        State(long lastCheckMs, String dismissedVersion, String lastSeenVersion) {
            this(lastCheckMs, dismissedVersion, lastSeenVersion, true);
        }

        State(long lastCheckMs, String dismissedVersion, String lastSeenVersion, boolean autoCheck) {
            this.lastCheckMs = lastCheckMs;
            this.dismissedVersion = dismissedVersion;
            this.lastSeenVersion = lastSeenVersion;
            this.autoCheck = autoCheck;
        }
    }

    /** Comparable version: numeric core plus an optional prerelease, null prerelease meaning stable. */
    static final class Version {
        final BigInteger[] core;
        // Each segment is a BigInteger (numeric) or a String (text); numbers sort before words.
        final Object[] pre;

        Version(BigInteger[] core, Object[] pre) {
            this.core = core;
            this.pre = pre;
        }
    }

    static final List<String> WHATS_NEW = Collections.unmodifiableList(Arrays.asList(
        "Musubi is now built for Android 16. It still works on Android 5 and newer."));

    /** Only for people whose "Ask to open Musubi" the update turned off. */
    static final String ASK_OPEN_NOTE = "Android now needs your permission for Ask to open Musubi, the notification you get when a "
        + "controller turns on. It's off until you allow it.";

    static String channel(boolean playStore) {
        return playStore ? "play" : "android";
    }

    private static boolean isDigits(String part) {
        if (part.isEmpty()) return false;
        for (int i = 0; i < part.length(); i++) {
            char c = part.charAt(i);
            if (c < '0' || c > '9') return false;
        }
        return true;
    }

    private static boolean isAsciiAlnumOrDash(String part) {
        if (part.isEmpty()) return false;
        for (int i = 0; i < part.length(); i++) {
            char c = part.charAt(i);
            if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || c == '-')) return false;
        }
        return true;
    }

    /** 'v0.11.0-beta.1' to a Version, or null if it isn't one. */
    static Version parseVersion(String text) {
        if (text == null) return null;
        String value = text.trim();
        if (value.startsWith("v") || value.startsWith("V")) value = value.substring(1);
        int dash = value.indexOf('-');
        String coreText = dash < 0 ? value : value.substring(0, dash);
        String[] parts = coreText.split("\\.", -1);
        // Musubi versions carry at least major.minor, so a bare '1' is junk, not a version.
        if (parts.length < 2) return null;
        BigInteger[] core = new BigInteger[parts.length];
        for (int i = 0; i < parts.length; i++) {
            if (!isDigits(parts[i])) return null;
            core[i] = new BigInteger(parts[i]);
        }
        if (dash < 0) return new Version(core, null);
        String preText = value.substring(dash + 1);
        if (preText.isEmpty()) return null;  // A dangling '-' means the prerelease was cut off.
        String[] segments = preText.split("\\.", -1);
        Object[] pre = new Object[segments.length];
        for (int i = 0; i < segments.length; i++) {
            if (isDigits(segments[i])) pre[i] = new BigInteger(segments[i]);
            else if (isAsciiAlnumOrDash(segments[i])) pre[i] = segments[i];
            else return null;
        }
        return new Version(core, pre);
    }

    private static int comparePre(Object[] a, Object[] b) {
        for (int i = 0; i < Math.min(a.length, b.length); i++) {
            boolean aNum = a[i] instanceof BigInteger, bNum = b[i] instanceof BigInteger;
            int c;
            if (aNum && bNum) c = ((BigInteger) a[i]).compareTo((BigInteger) b[i]);
            else if (aNum != bNum) c = aNum ? -1 : 1;
            else c = ((String) a[i]).compareTo((String) b[i]);
            if (c != 0) return c;
        }
        return Integer.compare(a.length, b.length);
    }

    /** True if candidate is a release newer than current; broken versions are never newer. */
    static boolean isNewer(String candidate, String current) {
        Version a = parseVersion(candidate), b = parseVersion(current);
        if (a == null || b == null) return false;
        // Zero pad so 0.11 beats 0.10.9 and 0.11 is just 0.11.0.
        int size = Math.max(a.core.length, b.core.length);
        for (int i = 0; i < size; i++) {
            BigInteger x = i < a.core.length ? a.core[i] : BigInteger.ZERO;
            BigInteger y = i < b.core.length ? b.core[i] : BigInteger.ZERO;
            int c = x.compareTo(y);
            if (c != 0) return c > 0;
        }
        // A stable release beats a prerelease of the same core.
        if (a.pre == null || b.pre == null) return b.pre != null;
        return comparePre(a.pre, b.pre) > 0;
    }

    /** The URI's host, or "" when it has none ('https://user@/x' and 'https:///x' parse but name no host). */
    private static String hostOf(URI uri) {
        String host = uri.getHost();
        return host == null ? "" : host;
    }

    /** Only an https link from the feed is worth opening; anything else falls back to the caller's page. */
    static String safeDownloadUrl(String url, String fallbackUrl) {
        if (url == null) return fallbackUrl;
        String stripped = url.trim();
        try {
            URI uri = new URI(stripped);
            if ("https".equalsIgnoreCase(uri.getScheme()) && !hostOf(uri).isEmpty() && uri.getRawUserInfo() == null) {
                return stripped;
            }
        } catch (URISyntaxException invalid) {
            // Falls through to the fallback.
        }
        return fallbackUrl;
    }

    /** Allow https with a host, and local http only when requested. */
    static boolean isAllowedFeedUrl(String value, boolean allowLocalHttp) {
        if (value == null) return false;
        URI uri;
        try {
            uri = new URI(value);
        } catch (URISyntaxException invalid) {
            return false;
        }
        String host = hostOf(uri);
        if (uri.getRawUserInfo() != null) return false;
        if ("https".equalsIgnoreCase(uri.getScheme()) && !host.isEmpty()) return true;
        if (!allowLocalHttp || !"http".equalsIgnoreCase(uri.getScheme())) return false;
        host = host.toLowerCase(Locale.ROOT);
        return host.equals("127.0.0.1") || host.equals("localhost") || host.equals("::1") || host.equals("[::1]");
    }

    /** An https feed may never fall back to http, not even on this machine. */
    static boolean allowLocalHttpFor(String initialUrl) {
        return !initialUrl.toLowerCase(Locale.ROOT).startsWith("https:");
    }

    private static List<String> feedNotes(Map<?, ?> entry, Map<?, ?> root) {
        Object raw = entry.containsKey("notes") ? entry.get("notes") : root.get("notes");
        List<?> lines;
        if (raw instanceof List) lines = (List<?>) raw;
        else if (raw instanceof String) lines = Arrays.asList(((String) raw).split("\r\n|\n|\r", -1));
        else lines = Collections.emptyList();
        List<String> notes = new ArrayList<>();
        for (Object line : lines) {
            String text = line instanceof String ? ((String) line).trim() : "";
            if (!text.isEmpty()) {
                if (text.length() > MAX_NOTE_CHARS) {
                    int end = MAX_NOTE_CHARS;
                    if (Character.isHighSurrogate(text.charAt(end - 1))) end--;  // Never cut an emoji in half.
                    text = text.substring(0, end);
                }
                notes.add(text);
            }
            if (notes.size() == MAX_NOTES) break;
        }
        return Collections.unmodifiableList(notes);
    }

    /** Turns the feed's JSON into a Release for one channel, or throws IllegalArgumentException. */
    static Release parseFeed(String rawJson, String channel, String fallbackDownloadUrl) {
        Object data = Json.parse(rawJson);
        if (!(data instanceof Map)) throw new IllegalArgumentException("Update feed is not a JSON object.");
        Map<?, ?> root = (Map<?, ?>) data;
        Object entryValue = root.get(channel);
        if (!(entryValue instanceof Map)) {
            throw new IllegalArgumentException("Update feed has no usable '" + channel + "' entry.");
        }
        Map<?, ?> entry = (Map<?, ?>) entryValue;
        Object rawVersion = entry.get("version");
        if (!(rawVersion instanceof String) || parseVersion((String) rawVersion) == null) {
            throw new IllegalArgumentException("Update feed has an invalid version.");
        }
        String version = ((String) rawVersion).trim();
        if (version.startsWith("v") || version.startsWith("V")) version = version.substring(1);
        // Google Play updates only come from Google Play, so that channel never carries a link.
        Object rawUrl = entry.get("url");
        String url = "play".equals(channel) ? ""
            : safeDownloadUrl(rawUrl instanceof String ? (String) rawUrl : null, fallbackDownloadUrl);
        return new Release(version, url, feedNotes(entry, root));
    }

    static Release fetchLatest(String channel, String appVersion, String fallbackDownloadUrl) throws IOException {
        return fetchLatest(channel, UPDATES_URL, appVersion, fallbackDownloadUrl);
    }

    /** Asks the feed for the newest release of one channel, or throws IOException or IllegalArgumentException. */
    static Release fetchLatest(String channel, String url, String appVersion, String fallbackDownloadUrl)
            throws IOException {
        boolean allowLocalHttp = allowLocalHttpFor(url);
        String current = url;
        // Redirects are followed by hand so every hop can be checked before it is opened.
        for (int hop = 0; ; hop++) {
            if (!isAllowedFeedUrl(current, allowLocalHttp)) {
                throw new IOException("Update feed redirected to an insecure address.");
            }
            HttpURLConnection connection = null;
            try {
                connection = open(current, appVersion);
                int code = connection.getResponseCode();
                if (code == 301 || code == 302 || code == 303 || code == 307 || code == 308) {
                    if (hop >= MAX_REDIRECTS) throw new IOException("Update feed redirected too many times.");
                    String location = connection.getHeaderField("Location");
                    if (location == null || location.trim().isEmpty()) {
                        throw new IOException("Update feed redirected without a location.");
                    }
                    try {
                        current = new URI(current).resolve(location.trim()).toString();
                    } catch (URISyntaxException | IllegalArgumentException invalid) {
                        throw new IOException("Update feed redirected to an invalid address.");
                    }
                    continue;
                }
                if (code != 200) throw new IOException("Update feed answered HTTP " + code + ".");
                byte[] body = readLimited(connection.getInputStream());
                if (body.length > MAX_RESPONSE_BYTES) throw new IllegalArgumentException("Update feed is too large.");
                return parseFeed(decodeUtf8(body), channel, fallbackDownloadUrl);
            } finally {
                if (connection != null) connection.disconnect();
            }
        }
    }

    private static HttpURLConnection open(String address, String appVersion) throws IOException {
        java.net.URLConnection raw = new URL(address).openConnection();
        if (!(raw instanceof HttpURLConnection)) throw new IOException("Update feed is not an HTTP address.");
        HttpURLConnection connection = (HttpURLConnection) raw;
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(FETCH_TIMEOUT_MS);
        connection.setReadTimeout(FETCH_TIMEOUT_MS);
        connection.setRequestProperty("User-Agent", "Musubi/" + appVersion);
        connection.setRequestProperty("Accept", "application/json");
        return connection;
    }

    /** Reads one byte past the limit, so a too-big body is noticed without downloading all of it. */
    private static byte[] readLimited(InputStream in) throws IOException {
        try {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] chunk = new byte[4096];
            int remaining = MAX_RESPONSE_BYTES + 1;
            while (remaining > 0) {
                int n = in.read(chunk, 0, Math.min(chunk.length, remaining));
                if (n < 0) break;
                out.write(chunk, 0, n);
                remaining -= n;
            }
            return out.toByteArray();
        } finally {
            in.close();
        }
    }

    private static String decodeUtf8(byte[] body) {
        try {
            return StandardCharsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT)
                .onUnmappableCharacter(CodingErrorAction.REPORT)
                .decode(ByteBuffer.wrap(body)).toString();
        } catch (CharacterCodingException invalid) {
            throw new IllegalArgumentException("Update feed is not UTF-8.");
        }
    }

    /** One automatic check a day, so launching often doesn't hammer the feed. Google Play does its own. */
    static boolean shouldAutoCheck(boolean playStore, State state, long nowMs) {
        if (playStore || !state.autoCheck) return false;
        // A time in the future means the clock was wrong when it was saved, so check again.
        return state.lastCheckMs <= 0 || nowMs < state.lastCheckMs || nowMs - state.lastCheckMs >= CHECK_INTERVAL_MS;
    }

    /** A new release pops up once; Later keeps that version quiet until the next one. */
    static boolean shouldNotify(boolean playStore, Release release, String currentVersion, State state) {
        if (playStore || !state.autoCheck) return false;
        return isNewer(release.version, currentVersion) && !release.version.equals(state.dismissedVersion);
    }

    /** Show the What's new card when this launch first runs a version the user already had installed. */
    static boolean pendingWhatsNew(String currentVersion, State state, boolean existingInstall, List<String> notes) {
        if (notes.isEmpty() || parseVersion(currentVersion) == null) return false;
        // A brand-new install has nothing new to tell; an existing one that never saw a card does.
        if (state.lastSeenVersion == null) return existingInstall;
        return isNewer(currentVersion, state.lastSeenVersion);
    }

    /** True when this launch follows an update from a version older than the given one. */
    static boolean updatedFromBefore(String version, State state) {
        return state.lastSeenVersion == null || isNewer(version, state.lastSeenVersion);
    }

    /** A small strict JSON reader: objects, arrays, strings, numbers, booleans and null, nothing else. */
    private static final class Json {
        private final String s;
        private int i;

        private Json(String s) {
            this.s = s;
        }

        static Object parse(String text) {
            if (text == null) throw new IllegalArgumentException("Update feed is empty.");
            Json json = new Json(text);
            json.skipSpace();
            Object value = json.value(0);
            json.skipSpace();
            if (json.i != text.length()) throw json.fail("unexpected data after the feed");
            return value;
        }

        private IllegalArgumentException fail(String why) {
            return new IllegalArgumentException("Update feed is not valid JSON: " + why + " at " + i + ".");
        }

        private void skipSpace() {
            while (i < s.length()) {
                char c = s.charAt(i);
                if (c != ' ' && c != '\t' && c != '\n' && c != '\r') break;
                i++;
            }
        }

        private Object value(int depth) {
            if (i >= s.length()) throw fail("unexpected end");
            char c = s.charAt(i);
            if (c == '{') return object(depth + 1);
            if (c == '[') return array(depth + 1);
            if (c == '"') return string();
            if (s.startsWith("true", i)) { i += 4; return Boolean.TRUE; }
            if (s.startsWith("false", i)) { i += 5; return Boolean.FALSE; }
            if (s.startsWith("null", i)) { i += 4; return null; }
            return number();
        }

        private Map<String, Object> object(int depth) {
            if (depth > MAX_JSON_DEPTH) throw fail("nested too deeply");
            Map<String, Object> map = new LinkedHashMap<>();
            i++;
            skipSpace();
            if (peek() == '}') { i++; return map; }
            while (true) {
                skipSpace();
                if (peek() != '"') throw fail("expected a key");
                String key = string();
                skipSpace();
                if (peek() != ':') throw fail("expected ':'");
                i++;
                skipSpace();
                map.put(key, value(depth));
                skipSpace();
                char c = peek();
                i++;
                if (c == '}') return map;
                if (c != ',') throw fail("expected ',' or '}'");
            }
        }

        private List<Object> array(int depth) {
            if (depth > MAX_JSON_DEPTH) throw fail("nested too deeply");
            List<Object> list = new ArrayList<>();
            i++;
            skipSpace();
            if (peek() == ']') { i++; return list; }
            while (true) {
                skipSpace();
                list.add(value(depth));
                skipSpace();
                char c = peek();
                i++;
                if (c == ']') return list;
                if (c != ',') throw fail("expected ',' or ']'");
            }
        }

        /** The next char, or 0 at the end, which no valid token starts with. */
        private char peek() {
            return i < s.length() ? s.charAt(i) : 0;
        }

        private String string() {
            i++;
            StringBuilder out = new StringBuilder();
            while (true) {
                if (i >= s.length()) throw fail("unterminated string");
                char c = s.charAt(i++);
                if (c == '"') return out.toString();
                if (c < 0x20) throw fail("control character in string");
                if (c != '\\') { out.append(c); continue; }
                if (i >= s.length()) throw fail("unterminated string");
                char e = s.charAt(i++);
                switch (e) {
                    case '"': out.append('"'); break;
                    case '\\': out.append('\\'); break;
                    case '/': out.append('/'); break;
                    case 'b': out.append('\b'); break;
                    case 'f': out.append('\f'); break;
                    case 'n': out.append('\n'); break;
                    case 'r': out.append('\r'); break;
                    case 't': out.append('\t'); break;
                    case 'u':
                        if (i + 4 > s.length()) throw fail("short \\u escape");
                        int code = 0;
                        for (int k = 0; k < 4; k++) {
                            int digit = Character.digit(s.charAt(i + k), 16);
                            // Character.digit also takes non-ASCII digits, which JSON does not.
                            if (digit < 0 || s.charAt(i + k) > 'f') throw fail("bad \\u escape");
                            code = code * 16 + digit;
                        }
                        i += 4;
                        out.append((char) code);
                        break;
                    default: throw fail("bad escape");
                }
            }
        }

        private Object number() {
            int start = i;
            if (peek() == '-') i++;
            if (peek() == '0') i++;
            else if (peek() >= '1' && peek() <= '9') digits();
            else throw fail("unexpected character");
            if (peek() == '.') {
                i++;
                if (!(peek() >= '0' && peek() <= '9')) throw fail("bad number");
                digits();
            }
            if (peek() == 'e' || peek() == 'E') {
                i++;
                if (peek() == '+' || peek() == '-') i++;
                if (!(peek() >= '0' && peek() <= '9')) throw fail("bad number");
                digits();
            }
            return Double.valueOf(s.substring(start, i));
        }

        private void digits() {
            while (peek() >= '0' && peek() <= '9') i++;
        }
    }
}
