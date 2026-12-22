package io.github.multex.musubi;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/** What happened on this phone, a line per event. Only the current file and the one before it are kept. */
final class PhoneLog {
    static final int MAX_BYTES = 64 * 1024;

    private final File current, previous;

    PhoneLog(File dir) {
        current = new File(dir, "musubi.log");
        previous = new File(dir, "musubi.old.log");
    }

    synchronized void add(String line) {
        if (current.length() > MAX_BYTES) current.renameTo(previous);
        String time = new SimpleDateFormat("yyyy-MM-dd HH:mm:ss ", Locale.US).format(new Date());
        try (FileOutputStream out = new FileOutputStream(current, true)) {
            out.write((time + line + "\n").getBytes(StandardCharsets.UTF_8));
        } catch (IOException ignored) {
            // A full or missing storage only costs the log.
        }
    }

    /** Writes the log to one file, oldest line first, then the other files that exist. */
    synchronized void copyTo(File target, File... others) throws IOException {
        try (FileOutputStream out = new FileOutputStream(target)) {
            append(previous, out);
            append(current, out);
            for (File other : others) {
                if (!other.exists()) continue;
                out.write(("\n" + other.getName() + "\n").getBytes(StandardCharsets.UTF_8));
                append(other, out);
            }
        }
    }

    private static void append(File source, FileOutputStream out) throws IOException {
        if (!source.exists()) return;
        try (FileInputStream in = new FileInputStream(source)) {
            byte[] buffer = new byte[8192];
            for (int length; (length = in.read(buffer)) > 0; ) out.write(buffer, 0, length);
        }
    }
}
