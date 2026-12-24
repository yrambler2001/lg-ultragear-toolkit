// Completes code discovery, names what can be named, and writes <out>.asm, <out>.lst, <out>.c and <out>.functions.tsv.
// Arguments: OUT_BASE TITLE THREADS [SYMBOLS_TSV]
//@category bin2src
import ghidra.app.cmd.disassemble.DisassembleCommand;
import ghidra.app.cmd.function.CreateFunctionCmd;
import ghidra.app.decompiler.*;
import ghidra.app.script.GhidraScript;
import ghidra.app.util.PseudoDisassembler;
import ghidra.program.model.address.*;
import ghidra.program.model.data.*;
import ghidra.program.model.listing.*;
import ghidra.program.model.mem.*;
import ghidra.program.model.symbol.*;
import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.regex.*;

public class ExportSource extends GhidraScript {
    private Listing listing;
    private Memory mem;
    private FunctionManager funcs;
    private boolean aeon;

    @Override
    public void run() throws Exception {
        String[] a = getScriptArgs();
        listing = currentProgram.getListing();
        mem = currentProgram.getMemory();
        funcs = currentProgram.getFunctionManager();
        aeon = currentProgram.getLanguage().getProcessor().toString().equals("AEON");

        int before = funcs.getFunctionCount();
        for (int pass = 0; pass < 6 && (aeon ? seedFromPointers() + seedGaps() : seedCalls8051() + seedGaps()) > 0; pass++) analyzeChanges(currentProgram);
        println("[bin2src] late functions: " + (funcs.getFunctionCount() - before));
        dropConstantRefs();
        int strings = defineStrings();
        int auto = nameFromStrings();
        for (Symbol s : currentProgram.getSymbolTable().getAllSymbols(false)) { // switch labels repeat in every function
            if (s.getName().matches("default|switchD|caseD_[0-9a-f]+")) s.setName(s.getName() + "_" + s.getAddress().toString(false), SourceType.ANALYSIS);
        }
        int user = a.length > 3 ? applySymbols(Path.of(a[3])) : 0;
        writeListing(a[0], a[1]);
        int[] c = writeC(a[0] + ".c", a[1], Integer.parseInt(a[2]));
        writeFunctions(a[0] + ".functions.tsv");

        long code = 0, total = 0;
        for (Instruction i : listing.getInstructions(true)) code += i.getLength();
        for (MemoryBlock b : mem.getBlocks()) if (b.isInitialized() && b.isExecute()) total += b.getSize();
        println(String.format("[bin2src] done: %s: %d functions, %d instructions, %d of %d bytes are code, %d strings, "
            + "%d auto names, %d symbols, %d decompiled, %d failed, %d with bad-data warnings",
            a[1], funcs.getFunctionCount(), listing.getNumInstructions(), code, total, strings, auto, user, c[0], c[1], c[2]));
    }

    // ------------------------------------------------------------------------------ discovery
    private boolean isCodeArea(Address x) {
        MemoryBlock b = mem.getBlock(x);
        return b != null && b.isInitialized() && b.isExecute();
    }

    /** A plausible function: decodes without errors along its flow and returns. */
    private boolean plausible(Address x) {
        try {
            PseudoDisassembler d = new PseudoDisassembler(currentProgram);
            d.setMaxInstructions(2000);
            return d.checkValidSubroutine(x, true, false, true);
        } catch (Exception e) { return false; }
    }

    private boolean makeFunction(Address x) {
        if (listing.getInstructionAt(x) == null) {
            if (listing.getInstructionContaining(x) != null || listing.getDefinedDataContaining(x) != null || !plausible(x)) return false;
            new DisassembleCommand(x, null, true).applyTo(currentProgram, monitor);
        }
        if (listing.getInstructionAt(x) == null || !new CreateFunctionCmd(x).applyTo(currentProgram, monitor)) return false;
        Function f = getFunctionAt(x);
        if (f == null || !isFragment(f)) return f != null;
        removeFunction(f); // a switch case whose jump table was not recovered
        return false;
    }

    /** True if the function jumps into the middle of another one. */
    private boolean isFragment(Function f) {
        for (Instruction i : listing.getInstructions(f.getBody(), true)) {
            if (!i.getFlowType().isJump()) continue;
            for (Address t : i.getFlows()) {
                Function o = funcs.getFunctionContaining(t);
                if (o == null || !o.equals(f) && !o.getEntryPoint().equals(t)) return true;
            }
        }
        return false;
    }

    /** Address just after the last instruction of the main code area. */
    private Address codeEnd() {
        // Stray decodes in data are isolated; the code proper is the run of functions that starts at the image start.
        Address end = currentProgram.getMinAddress();
        for (Function f : funcs.getFunctions(true)) {
            if (!isCodeArea(f.getEntryPoint())) continue;
            if (f.getEntryPoint().subtract(end) > 0x4000 && end.subtract(currentProgram.getMinAddress()) > 0x4000) break;
            Address m = f.getBody().getMaxAddress();
            if (m.compareTo(end) > 0) end = m;
        }
        return end;
    }

    /** Functions that are only reached through pointers in data (menu callbacks, driver tables). */
    private int seedFromPointers() throws Exception {
        Address lo = currentProgram.getMinAddress(), hi = codeEnd();
        int n = 0;
        for (MemoryBlock b : mem.getBlocks()) {
            if (!b.isInitialized()) continue;
            byte[] d = new byte[(int) b.getSize()];
            b.getBytes(b.getStart(), d);
            for (int i = 0; i + 4 <= d.length; i += 4) {
                long v = (d[i] & 255) | (d[i + 1] & 255) << 8 | (d[i + 2] & 255) << 16 | (long) (d[i + 3] & 255) << 24;
                if (v <= lo.getOffset() + 0x100 || v > hi.getOffset() || v < 0x1000) continue;
                Address at = b.getStart().add(i), to = toAddr(v);
                if (listing.getInstructionContaining(at) != null || funcs.getFunctionContaining(to) != null) continue;
                if (afterEnd(to) && makeFunction(to)) n++;
            }
        }
        return n;
    }

    /** 8051: most code is behind indirect jumps. Addresses that several LCALL byte patterns agree on are functions. */
    private int seedCalls8051() throws Exception {
        MemoryBlock b = mem.getBlock(currentProgram.getMinAddress());
        byte[] d = new byte[(int) b.getSize()];
        b.getBytes(b.getStart(), d);
        int[] calls = new int[0x10000];
        for (int i = 0; i + 3 <= d.length; i++) if (d[i] == 0x12) calls[(d[i + 1] & 255) << 8 | d[i + 2] & 255]++;
        int n = 0;
        for (int t = 0x80; t < d.length; t++) {
            if (calls[t] < 2 || !returnsBefore(d, t)) continue;
            Address x = b.getStart().add(t);
            if (funcs.getFunctionContaining(x) == null && makeFunction(x)) n++;
        }
        return n;
    }

    /** The bytes before a function end the previous one: RET, RETI, LJMP, SJMP, AJMP or JMP @A+DPTR. */
    private static boolean returnsBefore(byte[] d, int t) {
        int a = d[t - 1] & 255, b = d[t - 2] & 255, c = d[t - 3] & 255;
        return a == 0x22 || a == 0x32 || a == 0x73 || c == 0x02 || b == 0x80 || (b & 31) == 1;
    }

    /** True if the instruction before x does not run into x. */
    private boolean afterEnd(Address x) {
        Instruction p = listing.getInstructionBefore(x);
        if (p == null) return true;
        Address e = p.getMaxAddress().next();
        return e != null && e.compareTo(x) <= 0 && (!e.equals(x) || !p.hasFallthrough());
    }

    /** Undecoded bytes between functions, right behind a return or jump. */
    private int seedGaps() throws Exception {
        Address hi = aeon ? codeEnd() : currentProgram.getMinAddress().getAddressSpace().getAddress(mem.getBlock(currentProgram.getMinAddress()).getSize() - 1);
        List<Address> gaps = new ArrayList<>();
        for (Instruction i : listing.getInstructions(true)) {
            Address e = i.getMaxAddress().next();
            if (e == null || e.compareTo(hi) > 0) break;
            if (!i.hasFallthrough() && listing.getInstructionAt(e) == null && listing.getDefinedDataContaining(e) == null) gaps.add(e);
        }
        int n = 0;
        for (Address g : gaps) if (isCodeArea(g) && !zeros(g) && makeFunction(g)) n++;
        return n;
    }

    /** Images based at 0: a small number loaded into a register is a number, not a pointer to the vectors. */
    private void dropConstantRefs() {
        for (Instruction i : listing.getInstructions(true)) for (Reference r : i.getReferencesFrom()) {
            if (r.getReferenceType() == RefType.DATA && r.getToAddress().getOffset() < 0x2000) currentProgram.getReferenceManager().delete(r);
        }
    }

    private boolean zeros(Address x) {
        byte[] d = new byte[4];
        try { mem.getBytes(x, d); } catch (MemoryAccessException e) { return true; }
        return d[0] == 0 && d[1] == 0 && d[2] == 0 && d[3] == 0;
    }

    // -------------------------------------------------------------------------------- naming
    private int defineStrings() throws Exception {
        for (MemoryBlock b : mem.getBlocks()) {
            if (!b.isInitialized()) continue;
            byte[] d = new byte[(int) b.getSize()];
            b.getBytes(b.getStart(), d);
            for (int i = 0; i < d.length; i++) {
                int e = i;
                while (e < d.length && (d[e] >= 0x20 && d[e] < 0x7f || d[e] == 9 || d[e] == 10 || d[e] == 13 || d[e] == 27)) e++;
                if (e == i) continue;
                Address x = b.getStart().add(i);
                boolean referenced = currentProgram.getReferenceManager().hasReferencesTo(x);
                boolean ok = e < d.length && d[e] == 0 && e - i >= (referenced ? 3 : 6) && (referenced || i == 0 || d[i - 1] == 0);
                if (ok && listing.isUndefined(x, b.getStart().add(e))) {
                    listing.createData(x, TerminatedStringDataType.dataType);
                }
                if (ok) i = e;
            }
        }
        int n = 0;
        for (Data s : listing.getDefinedData(true)) if (s.getValue() instanceof String) {
            // Lets the decompiler print the text instead of a symbol.
            MutabilitySettingsDefinition.DEF.setChoice(s, MutabilitySettingsDefinition.CONSTANT);
            n++;
        }
        return n;
    }

    private static final Pattern NAME = Pattern.compile("^\\W{0,2}((?:MDrv|MApi|MHal|HAL|Hal|msAPI|MsOS|HDCPHandler|drv|hal|msWarpingInit|msDrv)_?[A-Za-z0-9_]{5,60})");

    /** Functions that print their own name. Only unique one-to-one matches are used; they get the prefix "auto_". */
    private int nameFromStrings() throws Exception {
        Map<String, Set<Function>> users = new TreeMap<>();
        Map<Function, Set<String>> names = new HashMap<>();
        for (Data d : listing.getDefinedData(true)) {
            if (!(d.getValue() instanceof String s)) continue;
            Matcher m = NAME.matcher(s);
            if (!m.find()) continue;
            for (Reference r : getReferencesTo(d.getAddress())) {
                Function f = getFunctionContaining(r.getFromAddress());
                if (f == null) continue;
                users.computeIfAbsent(m.group(1), k -> new HashSet<>()).add(f);
                names.computeIfAbsent(f, k -> new HashSet<>()).add(m.group(1));
            }
        }
        int n = 0;
        for (var e : users.entrySet()) {
            if (e.getValue().size() != 1) continue;
            Function f = e.getValue().iterator().next();
            if (names.get(f).size() != 1 || f.getSymbol().getSource() == SourceType.USER_DEFINED) continue;
            f.setName("auto_" + e.getKey(), SourceType.ANALYSIS);
            n++;
        }
        return n;
    }

    /** ADDRESS <tab> func|data <tab> NAME [<tab> COMMENT] */
    private int applySymbols(Path file) throws Exception {
        int n = 0;
        for (String line : Files.readAllLines(file)) {
            if (line.isBlank() || line.startsWith("#")) continue;
            String[] p = line.split("\t", 4);
            if (p.length < 3) throw new IllegalArgumentException(file + ": bad line: " + line);
            Address x = toAddr(Long.parseLong(p[0].replaceFirst("^0x", ""), 16));
            if (p[1].equals("func")) {
                Function f = getFunctionAt(x);
                if (f == null) f = makeFunction(x) ? getFunctionAt(x) : null;
                if (f == null) { println("[bin2src] warning: no function at " + x + " for " + p[2]); continue; }
                f.setName(p[2], SourceType.USER_DEFINED);
                if (p.length > 3) f.setComment(p[3]);
            } else {
                createLabel(x, p[2], true, SourceType.USER_DEFINED);
                if (p.length > 3) setEOLComment(x, p[3]);
            }
            n++;
        }
        return n;
    }

    // -------------------------------------------------------------------------------- export
    private static PrintWriter open(String f) throws IOException {
        return new PrintWriter(new BufferedWriter(new FileWriter(f, StandardCharsets.UTF_8), 1 << 20)) {
            @Override
            public void write(String s) { super.write(clean(s)); }
        };
    }

    private static final Pattern RAM = Pattern.compile("(?<=[A-Za-z0-9_]_)ram_(?=[0-9a-f]{8})|(?<![A-Za-z0-9])ram:(?=[0-9a-f]{8})");

    /** Drops the address space from names and addresses; AEON programs have only one: FUN_ram_00203800 -> FUN_00203800. */
    private static String clean(String s) {
        return s.contains("ram") ? RAM.matcher(s).replaceAll("") : s;
    }

    private static String quote(String s) {
        StringBuilder o = new StringBuilder("\"");
        for (char c : s.toCharArray()) {
            if (c == '"' || c == '\\') o.append('\\').append(c);
            else if (c >= 0x20 && c < 0x7f) o.append(c);
            else o.append(String.format("\\%03o", (int) c & 255));
        }
        return o.append('"').toString();
    }

    private void writeListing(String out, String title) throws Exception {
        CodeUnitFormat fmt = new CodeUnitFormat(new CodeUnitFormatOptions(
            CodeUnitFormatOptions.ShowBlockName.NEVER, CodeUnitFormatOptions.ShowNamespace.NEVER));
        try (PrintWriter asm = open(out + ".asm"); PrintWriter lst = open(out + ".lst")) {
            String head = String.format("; %s%n; %s, made by bin2src from Ghidra%n", title, currentProgram.getLanguageID());
            asm.print(head);
            lst.print(head);
            for (MemoryBlock b : mem.getBlocks()) {
                String sec = String.format("%n; ---- block %s %s-%s%s%n", b.getName(), b.getStart(), b.getEnd(), b.isInitialized() ? "" : " (no contents)");
                asm.print(sec);
                lst.print(sec);
                if (!b.isInitialized()) {
                    asm.printf("        .org 0x%x%n        .space 0x%x%n", b.getStart().getOffset(), b.getSize());
                    continue;
                }
                asm.printf("        .org 0x%x%n", b.getStart().getOffset());
                Address x = b.getStart();
                while (x != null && x.compareTo(b.getEnd()) <= 0) {
                    monitor.checkCancelled();
                    x = emit(x, b, fmt, asm, lst);
                }
            }
        }
    }

    /** Writes one instruction, data item or run of raw bytes, and returns the next address. */
    private Address emit(Address x, MemoryBlock b, CodeUnitFormat fmt, PrintWriter asm, PrintWriter lst) throws Exception {
        Function f = funcs.getFunctionAt(x);
        if (f != null) {
            String s = String.format("%n; =============== %s ===============%n", f.getPrototypeString(false, false));
            if (f.getComment() != null) s += "; " + f.getComment().replace("\n", "\n; ") + System.lineSeparator();
            asm.print(s);
            lst.print(s);
        }
        Symbol l = currentProgram.getSymbolTable().getPrimarySymbol(x);
        if (l != null) {
            asm.println(l.getName() + ":");
            lst.printf("%s  %-16s %s:%n", x, "", l.getName());
        }
        String text, note = "";
        int len;
        CodeUnit u = listing.getCodeUnitAt(x);
        if (u instanceof Instruction i) {
            len = i.getLength();
            StringBuilder ops = new StringBuilder();
            for (int k = 0; k < i.getNumOperands(); k++) {
                ops.append(k == 0 ? "" : ",").append(fmt.getOperandRepresentationString(i, k));
            }
            text = String.format("%-12s%s", i.getMnemonicString(), ops);
            for (Reference r : i.getReferencesFrom()) {
                Data d = listing.getDefinedDataAt(r.getToAddress());
                if (d != null && d.getValue() instanceof String s) note = "  ; " + quote(s);
            }
        } else if (u instanceof Data d && isText(d)) {
            len = d.getLength();
            text = ".asciz      " + quote((String) d.getValue());
        } else if (u instanceof Data d && d.isPointer() && d.getLength() == 4) {
            len = 4;
            Symbol t = d.getValue() instanceof Address to ? getSymbolAt(to) : null;
            text = ".long       " + (t != null ? t.getName() : "0x" + d.getValue());
        } else if (listing.getDefinedDataContaining(x) instanceof Data d) { // tables, wide strings
            len = (int) Math.min(16, d.getMaxAddress().subtract(x) + 1);
            text = ".byte       " + bytes(x, len, ",0x", "0x");
        } else { // up to 16 raw bytes, stopping at anything that needs its own line
            len = 1;
            while (len < 16 && x.getOffset() + len <= b.getEnd().getOffset()) {
                Address y = x.add(len);
                CodeUnit v = listing.getCodeUnitAt(y);
                if (!(v instanceof Data e) || e.isDefined() || currentProgram.getSymbolTable().hasSymbol(y) || (y.getOffset() & 15) == 0) break;
                len++;
            }
            text = ".byte       " + bytes(x, len, ",0x", "0x");
        }
        String c = listing.getComment(CommentType.EOL, x);
        if (c != null) note += "  ; " + c;
        asm.println("        " + text + note);
        lst.printf("%s  %-16s     %s%s%n", x, len <= 16 ? bytes(x, len, "", "") : bytes(x, 14, "", "") + "..", text, note);
        return x.getOffset() + len > b.getEnd().getOffset() ? null : x.add(len);
    }

    /** True if .asciz with the quoted text gives exactly the bytes in memory. */
    private boolean isText(Data d) throws MemoryAccessException {
        if (!(d.getValue() instanceof String s) || d.getLength() != s.length() + 1) return false;
        for (byte b : d.getBytes()) if (b < 0) return false;
        return d.getBytes()[s.length()] == 0;
    }

    private String bytes(Address x, int n, String sep, String first) throws MemoryAccessException {
        byte[] d = new byte[n];
        mem.getBytes(x, d);
        StringBuilder s = new StringBuilder(first);
        for (int i = 0; i < n; i++) s.append(i == 0 ? "" : sep).append(String.format("%02x", d[i]));
        return s.toString();
    }

    private static final String TYPES = """
        typedef unsigned char undefined, undefined1, byte, uchar;
        typedef unsigned short undefined2, ushort, word;
        typedef unsigned int undefined3, undefined4, uint, dword;
        typedef unsigned long long undefined5, undefined6, undefined7, undefined8, ulonglong, qword;
        typedef signed char sbyte;
        typedef long long longlong;
        typedef void code();
        #ifndef __cplusplus
        typedef _Bool bool;
        #define true 1
        #define false 0
        #endif
        """;

    private int[] writeC(String out, String title, int threads) throws Exception {
        List<Function> all = new ArrayList<>();
        for (Function f : funcs.getFunctions(true)) if (!f.isExternal()) all.add(f);
        ExecutorService pool = Executors.newFixedThreadPool(threads);
        BlockingQueue<DecompInterface> free = new LinkedBlockingQueue<>();
        for (int i = 0; i < threads; i++) {
            DecompInterface d = new DecompInterface();
            DecompileOptions o = new DecompileOptions();
            o.grabFromProgram(currentProgram);
            d.setOptions(o);
            d.toggleSyntaxTree(false);
            if (!d.openProgram(currentProgram)) throw new IOException("decompiler: " + d.getLastMessage());
            free.add(d);
        }
        List<Future<DecompileResults>> jobs = new ArrayList<>();
        for (Function f : all) jobs.add(pool.submit(() -> {
            DecompInterface d = free.take();
            try { return d.decompileFunction(f, 30, monitor); } finally { free.add(d); }
        }));
        int done = 0, failed = 0, bad = 0;
        try (PrintWriter w = open(out)) {
            w.printf("/* %s%n * %s, decompiled by Ghidra. Pseudocode: for reading, it does not compile back. */%n%n", title, currentProgram.getLanguageID());
            w.println(TYPES);
            for (int i = 0; i < jobs.size(); i++) {
                DecompileResults r = jobs.get(i).get();
                Function f = all.get(i);
                w.printf("//----- (%s) %s%n", f.getEntryPoint(), "-".repeat(56));
                if (r.decompileCompleted() && r.getDecompiledFunction() != null) {
                    String c = r.getDecompiledFunction().getC();
                    if (c.contains("bad instruction data")) bad++;
                    w.println(c.strip() + "\n");
                    done++;
                } else {
                    w.printf("// %s: decompilation failed: %s%n%n", f.getName(), String.valueOf(r.getErrorMessage()).strip());
                    failed++;
                }
            }
        } finally {
            pool.shutdownNow();
            for (DecompInterface d : free) d.dispose();
        }
        return new int[] { done, failed, bad };
    }

    private void writeFunctions(String out) throws Exception {
        try (PrintWriter w = open(out)) {
            w.println("address\tsize\tname\tcallers\tcallees\tstrings");
            for (Function f : funcs.getFunctions(true)) {
                Set<String> s = new LinkedHashSet<>();
                for (Instruction i : listing.getInstructions(f.getBody(), true)) for (Reference r : i.getReferencesFrom()) {
                    Data d = listing.getDefinedDataAt(r.getToAddress());
                    if (d != null && d.getValue() instanceof String t && s.size() < 12) s.add(quote(t));
                }
                w.printf("%s\t%d\t%s\t%d\t%d\t%s%n", f.getEntryPoint(), f.getBody().getNumAddresses(), f.getName(),
                    f.getCallingFunctions(monitor).size(), f.getCalledFunctions(monitor).size(), String.join(" ", s));
            }
        }
    }
}
