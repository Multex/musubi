package io.github.multex.musubi;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;

public class PhoneLogTest {
    private static void check(boolean ok, String what) {
        if (!ok) throw new AssertionError(what);
    }

    private static String read(File file) throws IOException {
        return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
    }

    public static void main(String[] args) throws IOException {
        File dir = Files.createTempDirectory("musubi-log").toFile();
        File current = new File(dir, "musubi.log"), previous = new File(dir, "musubi.old.log"), shared = new File(dir, "shared.txt");
        PhoneLog log = new PhoneLog(dir);

        log.copyTo(shared);
        check(read(shared).isEmpty(), "sharing before the first line gives an empty file");

        log.add("first");
        log.add("output \u8054\u60f3");
        check(read(current).matches("\\d{4}-\\d\\d-\\d\\d \\d\\d:\\d\\d:\\d\\d first\n[-\\d]+ [:\\d]+ output \u8054\u60f3\n"), "one dated UTF-8 line each");

        // Filling it several times over must never leave more than two files' worth.
        String filler = new String(new char[1000]).replace('\0', 'x');
        for (int i = 0; i < 300; i++) log.add(i + " " + filler);
        check(current.length() <= PhoneLog.MAX_BYTES + 1100 && previous.length() <= PhoneLog.MAX_BYTES + 1100, "both files stay small");
        check(dir.listFiles().length == 3, "only two log files are kept");

        File stats = new File(dir, "stats.txt");
        Files.write(stats.toPath(), "stat line\n".getBytes(StandardCharsets.UTF_8));
        log.add("last");
        log.copyTo(shared, new File(dir, "missing.txt"), stats);
        String text = read(shared);
        check(text.indexOf(" 299 ") > text.indexOf(" 298 ") && text.indexOf(" 298 ") > text.indexOf(" 200 "), "oldest first across both files");
        check(text.endsWith(" last\n\nstats.txt\nstat line\n") && !text.contains("missing"), "existing extra files follow the log");

        new PhoneLog(new File(dir, "nowhere")).add("a missing folder is not a crash");

        for (File file : dir.listFiles()) file.delete();
        dir.delete();
        System.out.println("PhoneLogTest OK");
    }
}
