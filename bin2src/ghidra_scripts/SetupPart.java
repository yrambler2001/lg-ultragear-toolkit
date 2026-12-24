// Prepares an imported part before analysis: extra memory blocks and entry points.
// Arguments (from parts.js):
//   block:NAME:START:SIZE:FLAGS   uninitialized read/write block, flag v = volatile (registers)
//   copy:NAME:START:FROM:SIZE     read/write block filled from another address (SRAM set up by the startup code)
//   file:NAME:START:SIZE:PATH     read-only bytes from the start of a file
//   entry:ADDR:NAME               program entry
//   vectors8051                   entries at every ljmp in the 8051 vector table
//@category bin2src
import ghidra.app.script.GhidraScript;
import ghidra.program.model.address.Address;
import ghidra.program.model.mem.MemoryBlock;
import ghidra.program.model.symbol.SourceType;
import java.io.*;

public class SetupPart extends GhidraScript {
    @Override
    public void run() throws Exception {
        var mem = currentProgram.getMemory();
        for (MemoryBlock b : mem.getBlocks()) if (b.isInitialized()) b.setPermissions(true, true, true);
        for (String arg : getScriptArgs()) {
            String[] p = arg.split(":", 5);
            switch (p[0]) {
                case "block" -> {
                    MemoryBlock b = mem.createUninitializedBlock(p[1], toAddr(Long.decode(p[2])), Long.decode(p[3]), false);
                    b.setPermissions(true, true, false);
                    b.setVolatile(p[4].contains("v"));
                }
                case "copy" -> {
                    // The image may end in trimmed zeros, so missing bytes stay zero.
                    byte[] d = new byte[Integer.decode(p[4].split(":")[0])];
                    Address from = toAddr(Long.decode(p[3]));
                    int have = (int) Math.min(d.length, mem.getBlock(from).getEnd().subtract(from) + 1);
                    mem.getBytes(from, d, 0, have);
                    MemoryBlock b = mem.createInitializedBlock(p[1], toAddr(Long.decode(p[2])), new ByteArrayInputStream(d), d.length, monitor, false);
                    b.setPermissions(true, true, false);
                }
                case "file" -> {
                    try (InputStream in = new FileInputStream(p[4])) {
                        MemoryBlock b = mem.createInitializedBlock(p[1], toAddr(Long.decode(p[2])), in, Long.decode(p[3]), monitor, false);
                        b.setPermissions(true, false, false);
                    }
                }
                case "entry" -> entry(toAddr(Long.decode(p[1])), p[2]);
                case "vectors8051" -> {
                    for (int v = 0; v <= 0x7b; v = v == 0 ? 3 : v + 8) {
                        Address a = toAddr(v);
                        if ((mem.getByte(a) & 0xff) == 2) entry(a, v == 0 ? "reset" : String.format("irq_%02x", v));
                    }
                }
                default -> { }
            }
        }
    }

    private void entry(Address a, String name) throws Exception {
        currentProgram.getSymbolTable().addExternalEntryPoint(a);
        disassemble(a);
        createFunction(a, name);
        createLabel(a, name, true, SourceType.USER_DEFINED);
    }
}
