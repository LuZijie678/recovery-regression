package cn.wu.hc5;

import com.google.gson.Gson;
import java.lang.reflect.Field;
import java.util.IdentityHashMap;
import java.util.LinkedHashMap;
import java.util.Map;
import org.objectweb.asm.Type;

/** One JVM per request. Only object IDs and whitelisted scalar values leave the JVM. */
public final class TunnelLog {
    static final String DESC = "(Ljava/lang/String;Lorg/apache/hc/client5/http/HttpRoute;"
            + "Lorg/apache/hc/core5/http/HttpRequest;Lorg/apache/hc/client5/http/classic/ExecRuntime;"
            + "Lorg/apache/hc/client5/http/protocol/HttpClientContext;)Z";
    private static final IdentityHashMap<Object, Integer> IDS = new IdentityHashMap<>();
    private static final Gson JSON = new Gson();

    static void emit(String event, Map<String, Object> data) {
        data.put("ev", event);
        data.put("run", System.getProperty("ab2.run"));
        data.put("logical", "L1");
        data.put("attempt", 1);
        System.out.println("AB2 " + JSON.toJson(data));
    }

    public static void mark(String event) { emit(event, new LinkedHashMap<>()); }

    public static void number(int value, String event) {
        Map<String, Object> data = new LinkedHashMap<>();
        data.put("value", event.equals("getCode") ? Integer.valueOf(value) : Boolean.valueOf(value != 0));
        emit(event, data);
    }

    private static Map<String, Object> identity(Object obj) {
        Map<String, Object> data = new LinkedHashMap<>();
        if (obj != null) {
            data.put("id", "obj-" + IDS.computeIfAbsent(obj, k -> IDS.size() + 1));
            data.put("type", obj.getClass().getName());
            data.put("descriptor", Type.getDescriptor(obj.getClass()));
        }
        return data;
    }

    public static void ref(Object obj, String event) {
        Map<String, Object> data = identity(obj);
        if (event.equals("exchangeId")) data.put("value", (String) obj);
        emit(event, data);
        if (event.equals("this")) {
            for (String name : new String[]{"authenticator", "proxyHttpProcessor", "reuseStrategy",
                                           "proxyAuthStrategy", "LOG"}) {
                try {
                    Field field = obj.getClass().getDeclaredField(name);
                    field.setAccessible(true);
                    Map<String, Object> record = identity(field.get(obj));
                    record.put("descriptor", Type.getDescriptor(field.getType()));
                    emit("field." + name, record);
                } catch (ReflectiveOperationException ex) {
                    mark("missing." + name);
                }
            }
        }
    }
}
