package cn.wu.m1.gt;

import java.io.ByteArrayInputStream;
import java.io.DataInputStream;
import java.io.IOException;
import java.nio.file.Path;
import java.util.*;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

/** Lightweight index of class names and nested-class bytecode metadata from a side's JAR. */
final class JarClassIndex {
    record ClassInfo(String binaryName, String superName, Set<String> interfaces,
                     Set<String> methods, Set<String> methodNames, int minLine, int maxLine, boolean synthetic) {}

    private record LocalKey(String owner, String simpleName) {}

    static final JarClassIndex EMPTY = new JarClassIndex(Set.of(), Map.of(), Map.of(), Map.of());

    private final Set<String> classNames;
    private final Map<String, ClassInfo> byName;
    private final Map<String, List<ClassInfo>> anonymousByOwner;
    private final Map<LocalKey, List<ClassInfo>> localsByOwnerAndName;

    private JarClassIndex(Set<String> classNames, Map<String, ClassInfo> byName,
                          Map<String, List<ClassInfo>> anonymousByOwner,
                          Map<LocalKey, List<ClassInfo>> localsByOwnerAndName) {
        this.classNames = classNames;
        this.byName = byName;
        this.anonymousByOwner = anonymousByOwner;
        this.localsByOwnerAndName = localsByOwnerAndName;
    }

    static JarClassIndex load(Path jarPath) throws IOException {
        if (jarPath == null) return EMPTY;
        Set<String> names = new HashSet<>();
        Map<String, ClassInfo> infos = new HashMap<>();
        Map<String, List<ClassInfo>> anonymous = new HashMap<>();
        Map<LocalKey, List<ClassInfo>> locals = new HashMap<>();
        try (ZipFile archive = new ZipFile(jarPath.toFile())) {
            Enumeration<? extends ZipEntry> entries = archive.entries();
            while (entries.hasMoreElements()) {
                ZipEntry entry = entries.nextElement();
                String entryName = entry.getName();
                if (entry.isDirectory() || !entryName.endsWith(".class")) continue;
                String binary = entryName.substring(0, entryName.length() - 6).replace('/', '.');
                names.add(binary);
                int dollar = binary.lastIndexOf('$');
                if (dollar <= 0 || dollar + 1 >= binary.length()) continue;
                String owner = binary.substring(0, dollar);
                String suffix = binary.substring(dollar + 1);
                int digits = leadingDigits(suffix);
                if (digits == 0) continue;
                ClassInfo info;
                try (var stream = archive.getInputStream(entry)) {
                    info = parseClass(binary, stream.readAllBytes());
                }
                if (info == null) continue;
                infos.put(binary, info);
                if (digits == suffix.length()) {
                    anonymous.computeIfAbsent(owner, ignored -> new ArrayList<>()).add(info);
                } else {
                    String simpleName = suffix.substring(digits);
                    locals.computeIfAbsent(new LocalKey(owner, simpleName), ignored -> new ArrayList<>()).add(info);
                }
            }
        }
        Comparator<ClassInfo> byIndex = Comparator.comparingInt(c -> leadingNumber(c.binaryName()));
        anonymous.values().forEach(list -> list.sort(byIndex));
        locals.values().forEach(list -> list.sort(byIndex));
        return new JarClassIndex(names, infos, anonymous, locals);
    }

    boolean isEmpty() {
        return classNames.isEmpty();
    }

    boolean contains(String binaryName) {
        return binaryName != null && classNames.contains(binaryName);
    }

    ClassInfo info(String binaryName) {
        return binaryName == null ? null : byName.get(binaryName);
    }

    List<ClassInfo> anonymousOf(String owner) {
        return anonymousByOwner.getOrDefault(owner, List.of());
    }

    List<ClassInfo> localsOf(String owner, String simpleName) {
        return localsByOwnerAndName.getOrDefault(new LocalKey(owner, simpleName), List.of());
    }

    private static int leadingDigits(String text) {
        int i = 0;
        while (i < text.length() && text.charAt(i) >= '0' && text.charAt(i) <= '9') i++;
        return i;
    }

    private static int leadingNumber(String binaryName) {
        int dollar = binaryName.lastIndexOf('$');
        String suffix = binaryName.substring(dollar + 1);
        int digits = leadingDigits(suffix);
        try {
            return Integer.parseInt(suffix.substring(0, digits));
        } catch (NumberFormatException ignored) {
            return Integer.MAX_VALUE;
        }
    }

    private static ClassInfo parseClass(String binaryName, byte[] bytes) {
        if (bytes.length < 10) return null;
        try (DataInputStream in = new DataInputStream(new ByteArrayInputStream(bytes))) {
            if (in.readInt() != 0xCAFEBABE) return null;
            in.readUnsignedShort(); // minor
            in.readUnsignedShort(); // major
            int cpCount = in.readUnsignedShort();
            String[] utf8 = new String[cpCount];
            int[] classNameIndex = new int[cpCount];
            for (int i = 1; i < cpCount; i++) {
                int tag = in.readUnsignedByte();
                switch (tag) {
                    case 1 -> utf8[i] = in.readUTF();
                    case 3, 4, 9, 10, 11, 12, 17, 18 -> skipFully(in, 4);
                    case 5, 6 -> {
                        skipFully(in, 8);
                        i++; // Long and Double occupy two constant pool slots.
                    }
                    case 7 -> classNameIndex[i] = in.readUnsignedShort();
                    case 8, 16, 19, 20 -> skipFully(in, 2);
                    case 15 -> skipFully(in, 3);
                    default -> {
                        return null;
                    }
                }
            }
            int accessFlags = in.readUnsignedShort();
            boolean synthetic = (accessFlags & 0x1000) != 0;
            in.readUnsignedShort(); // this_class
            String superName = resolveClassName(in.readUnsignedShort(), classNameIndex, utf8);
            int ifaceCount = in.readUnsignedShort();
            Set<String> interfaces = new LinkedHashSet<>();
            for (int i = 0; i < ifaceCount; i++) {
                String iface = resolveClassName(in.readUnsignedShort(), classNameIndex, utf8);
                if (iface != null) interfaces.add(iface);
            }
            int fieldCount = in.readUnsignedShort();
            for (int i = 0; i < fieldCount; i++) {
                skipFully(in, 6);
                skipAttributes(in);
            }
            int methodCount = in.readUnsignedShort();
            Set<String> methods = new HashSet<>();
            Set<String> methodNames = new HashSet<>();
            int[] lineBounds = new int[]{Integer.MAX_VALUE, 0};
            for (int i = 0; i < methodCount; i++) {
                in.readUnsignedShort(); // access_flags
                String name = resolveUtf8(in.readUnsignedShort(), utf8);
                String desc = resolveUtf8(in.readUnsignedShort(), utf8);
                if (name != null && !name.equals("<init>") && !name.equals("<clinit>")) {
                    methodNames.add(name);
                    if (desc != null) methods.add(name + desc);
                }
                int attrCount = in.readUnsignedShort();
                for (int a = 0; a < attrCount; a++) {
                    String attrName = resolveUtf8(in.readUnsignedShort(), utf8);
                    int attrLength = in.readInt();
                    if ("Code".equals(attrName) && attrLength >= 12) {
                        parseCodeLineNumbers(in, attrLength, utf8, lineBounds);
                    } else {
                        skipFully(in, attrLength);
                    }
                }
            }
            int minLine = lineBounds[1] > 0 ? lineBounds[0] : 0;
            int maxLine = lineBounds[1];
            return new ClassInfo(binaryName, superName, interfaces, methods, methodNames, minLine, maxLine, synthetic);
        } catch (IOException ignored) {
            return null;
        }
    }

    private static void parseCodeLineNumbers(DataInputStream in, int attrLength, String[] utf8, int[] bounds)
            throws IOException {
        byte[] payload = in.readNBytes(attrLength);
        if (payload.length != attrLength) throw new IOException("Truncated Code attribute");
        try (DataInputStream code = new DataInputStream(new ByteArrayInputStream(payload))) {
            code.readUnsignedShort(); // max_stack
            code.readUnsignedShort(); // max_locals
            int codeLength = code.readInt();
            skipFully(code, codeLength);
            int exCount = code.readUnsignedShort();
            skipFully(code, exCount * 8);
            int subCount = code.readUnsignedShort();
            for (int i = 0; i < subCount; i++) {
                String subName = resolveUtf8(code.readUnsignedShort(), utf8);
                int subLength = code.readInt();
                if ("LineNumberTable".equals(subName) && subLength >= 2) {
                    int entries = code.readUnsignedShort();
                    for (int e = 0; e < entries; e++) {
                        code.readUnsignedShort(); // start_pc
                        int line = code.readUnsignedShort();
                        if (line > 0) {
                            if (line < bounds[0]) bounds[0] = line;
                            if (line > bounds[1]) bounds[1] = line;
                        }
                    }
                } else {
                    skipFully(code, subLength);
                }
            }
        }
    }

    private static void skipAttributes(DataInputStream in) throws IOException {
        int count = in.readUnsignedShort();
        for (int i = 0; i < count; i++) {
            in.readUnsignedShort(); // name_index
            skipFully(in, in.readInt());
        }
    }

    private static void skipFully(DataInputStream in, int count) throws IOException {
        int remaining = count;
        while (remaining > 0) {
            int skipped = in.skipBytes(remaining);
            if (skipped <= 0) throw new IOException("Unexpected EOF while skipping class bytes");
            remaining -= skipped;
        }
    }

    private static String resolveUtf8(int index, String[] utf8) {
        return index > 0 && index < utf8.length ? utf8[index] : null;
    }

    private static String resolveClassName(int index, int[] classNameIndex, String[] utf8) {
        if (index <= 0 || index >= classNameIndex.length) return null;
        String internal = resolveUtf8(classNameIndex[index], utf8);
        return internal == null ? null : internal.replace('/', '.');
    }
}
