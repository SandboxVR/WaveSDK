import java.security.MessageDigest;
import java.util.Arrays;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import org.jf.dexlib2.DexFileFactory;
import org.jf.dexlib2.Opcode;
import org.jf.dexlib2.Opcodes;
import org.jf.dexlib2.builder.Label;
import org.jf.dexlib2.builder.MutableMethodImplementation;
import org.jf.dexlib2.builder.instruction.BuilderInstruction21t;
import org.jf.dexlib2.builder.instruction.BuilderInstruction22c;
import org.jf.dexlib2.builder.instruction.BuilderInstruction35c;
import org.jf.dexlib2.iface.ClassDef;
import org.jf.dexlib2.iface.Method;
import org.jf.dexlib2.iface.instruction.Instruction;
import org.jf.dexlib2.immutable.ImmutableClassDef;
import org.jf.dexlib2.immutable.ImmutableDexFile;
import org.jf.dexlib2.immutable.ImmutableMethod;
import org.jf.dexlib2.util.MethodUtil;
import org.jf.dexlib2.writer.pool.DexPool;

/** Replace only the virtual-wall portions of HTC's lifecycle entry points after grafting the helpers. */
public final class WireVirtualWall {
    private static final String OWNER = "Lcom/htc/vr/sdk/VRConfigServiceConnector;";
    private static final String CONNECTION = "Lcom/htc/vr/sdk/VRConfigServiceConnector$1;";
    private static final String PLATFORM = "Lcom/htc/vr/sdk/VRPlatform;";
    private static final String BINDER = "Landroid/os/IBinder;";

    // Ranges use DEX code units, with the end excluded. Registers are from the verified patch8
    // bodies. Hash those bodies before editing so a different vendor register layout cannot pass.
    private record Site(String type, String source, String descriptor, int start, int end,
                        String target, String argument, int receiverReg, int argumentReg) {}
    private static final List<Site> SITES = List.of(
        // Keep the config application's setOverlayBufferSize and client-ready setupFadeoutParameter.
        new Site(OWNER, "onConfigChanged", "(Landroid/os/Bundle;)V", 0x5f, 0x72,
                 "requestWallConfigUpdate", "", 4, 0),
        new Site(OWNER, "triggerClientReady", "()V", 0x62, 0x6c,
                 "requestWallClientUpdate", "", 5, 0),
        // Keep the outer instance load into v2 in both callbacks and the original null binder branch.
        new Site(CONNECTION, "onServiceConnected", "(Landroid/content/ComponentName;" + BINDER + ")V",
                 0x17, 0x2d, "wallServiceReady", BINDER, 2, 3),
        new Site(CONNECTION, "onServiceDisconnected", "(Landroid/content/ComponentName;)V",
                 0x0b, 0x15, "wallServiceGone", "", 2, 0),
        // Publish the Handler HTC constructed; retire before HTC unbinds and quits its looper.
        new Site(OWNER, "onCreate", "(Landroid/app/Activity;Landroid/os/Bundle;)V", 0x49, 0x4b,
                 "wallHandlerReady", "Landroid/os/Handler;", 3, 5),
        new Site(OWNER, "onDestroy", "()V", 0, 0, "retireWallUpdates", "", 3, 0),
        // The renderer emits this notification when its overlay manager is going away.
        new Site(PLATFORM, "triggerClientPause", "()V", 0, 0, "wallOverlayGone", "", 0, 0)
    );

    private static ImmutableClassDef withMethods(ClassDef type, Iterable<? extends Method> methods) {
        return new ImmutableClassDef(type.getType(), type.getAccessFlags(), type.getSuperclass(),
                type.getInterfaces(), type.getSourceFile(), type.getAnnotations(), type.getFields(), methods);
    }

    private static void verifyOriginalMethods(Map<String, ClassDef> classes, Opcodes opcodes) throws Exception {
        MessageDigest sha256 = MessageDigest.getInstance("SHA-256");
        for (Site site : SITES) {
            ClassDef type = classes.get(site.type);
            Method method = Graft.method(type, site.source, site.descriptor);
            // Ignore added helper fields/methods and global DEX pool numbering. Preserve the
            // original implementations, registers, branches, references, source lines and ABI.
            ClassDef isolated = new ImmutableClassDef(type.getType(), type.getAccessFlags(), type.getSuperclass(),
                    type.getInterfaces(), type.getSourceFile(), type.getAnnotations(), List.of(), List.of(method));
            sha256.update(Graft.canonical(isolated, opcodes));
        }
        String actual = java.util.HexFormat.of().formatHex(sha256.digest());
        Graft.check(actual.equals("e71b2e1a6a5e68aea929a4df9f6c0de5ff63c04a9e959b2c9a14ef293ca61550"), "Unexpected patch8 virtual-wall methods: " + actual);
    }

    private static int indexAt(Method method, int address) {
        int pc = 0;
        int index = 0;
        for (Instruction instruction : method.getImplementation().getInstructions()) {
            if (pc == address) return index;
            pc += instruction.getCodeUnits();
            index++;
        }
        if (pc == address) return index;
        throw new IllegalStateException("Not an instruction boundary in " + method + ": " + address);
    }

    private static Method wire(ClassDef type, Method source, Method target, Site site) {
        Graft.check(!MethodUtil.isDirect(target) && target.getImplementation() != null,
                "Expected virtual helper with an implementation: " + target);
        BuilderInstruction35c call = new BuilderInstruction35c(Opcode.INVOKE_VIRTUAL,
                site.argument.isEmpty() ? 1 : 2, site.receiverReg, site.argumentReg, 0, 0, 0, target);
        MutableMethodImplementation body = new MutableMethodImplementation(source.getImplementation());
        int first = indexAt(source, site.start);
        int limit = indexAt(source, site.end);
        if (PLATFORM.equals(site.type)) {
            // v2 is the platform instance. The original first instruction initializes v0.
            // Leave HTC's remaining pause callbacks reachable even on a platform without a connector.
            Label originalEntry = body.newLabelForIndex(first);
            body.addInstruction(first, new BuilderInstruction22c(Opcode.IGET_OBJECT, site.receiverReg, 2,
                    Graft.field(type, "mConfigServiceConnector", OWNER)));
            body.addInstruction(first + 1, new BuilderInstruction21t(Opcode.IF_EQZ, site.receiverReg, originalEntry));
            body.addInstruction(first + 2, call);
        } else if (first == limit) {
            body.addInstruction(first, call);
        } else {
            // Keep labels at the entry of the replaced block. Dexlib relocates branch targets,
            // exception boundaries and debug items when the remainder of the block is removed.
            body.replaceInstruction(first, call);
            for (int i = limit - 1; i > first; --i) body.removeInstruction(i);
        }
        return new ImmutableMethod(source.getDefiningClass(), source.getName(), source.getParameters(),
                source.getReturnType(), source.getAccessFlags(), source.getAnnotations(),
                source.getHiddenApiRestrictions(), body);
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 2) throw new IllegalArgumentException("WireVirtualWall grafted.dex output.dex");
        Opcodes opcodes = DexFileFactory.loadDexFile(args[0], null).getOpcodes();
        Map<String, ClassDef> classes = Graft.dex(args[0]);
        verifyOriginalMethods(classes, opcodes);
        ClassDef owner = classes.get(OWNER);
        for (String typeName : List.of(OWNER, CONNECTION, PLATFORM)) {
            ClassDef type = classes.get(typeName);
            Map<String, Method> methods = new TreeMap<>();
            for (Method method : type.getMethods()) methods.put(Graft.key(method), method);
            for (Site site : SITES) {
                if (!site.type.equals(typeName)) continue;
                Method source = Graft.method(type, site.source, site.descriptor);
                Method target = Graft.method(owner, site.target, "(" + site.argument + ")V");
                methods.put(Graft.key(source), wire(type, source, target, site));
            }
            classes.put(typeName, withMethods(type, methods.values()));
        }
        DexPool.writeTo(args[1], new ImmutableDexFile(opcodes, classes.values()));
        Map<String, ClassDef> written = Graft.dex(args[1]);
        Graft.check(written.keySet().equals(classes.keySet()), "Class inventory changed while wiring virtual wall");
        for (Map.Entry<String, ClassDef> entry : classes.entrySet()) {
            String type = entry.getKey();
            Graft.check(Arrays.equals(Graft.canonical(entry.getValue(), opcodes),
                    Graft.canonical(written.get(type), opcodes)), "Unexpected emitted DEX content: " + type);
        }
        System.out.println("Verified " + SITES.size() + " virtual-wall call sites and round-tripped " + written.size() + " classes.");
    }
}
