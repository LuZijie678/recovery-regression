package cn.wu.cases.v3;

import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;

import cn.wu.agent.Recorder;

import java.io.IOException;
import java.io.InterruptedIOException;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.concurrent.TimeUnit;

/**
 * 适配 OkHttp 3.x 历史提交 JAR（含早期无 Builder 的 3b44fa37 与带 Builder 的 51e4e398）的 C1 驱动。
 */
public final class C1CommitDriver {

  private static OkHttpClient createClient(int readTimeoutMs) throws Exception {
    try {
      Class<?> builderCls = Class.forName("okhttp3.OkHttpClient$Builder");
      Object builder = builderCls.getDeclaredConstructor().newInstance();
      Method rt = builderCls.getMethod("readTimeout", long.class, TimeUnit.class);
      rt.invoke(builder, (long) readTimeoutMs, TimeUnit.MILLISECONDS);
      Method build = builderCls.getMethod("build");
      return (OkHttpClient) build.invoke(builder);
    } catch (ClassNotFoundException e) {
      OkHttpClient client = new OkHttpClient();
      Method setRt = OkHttpClient.class.getMethod("setReadTimeout", long.class, TimeUnit.class);
      setRt.invoke(client, (long) readTimeoutMs, TimeUnit.MILLISECONDS);
      return client;
    }
  }

  private static Response executeCall(OkHttpClient client, Request req) throws IOException {
    try {
      Method newCall = client.getClass().getMethod("newCall", Request.class);
      Object call = newCall.invoke(client, req);
      Method exec = call.getClass().getMethod("execute");
      exec.setAccessible(true);
      return (Response) exec.invoke(call);
    } catch (InvocationTargetException e) {
      Throwable cause = e.getCause();
      if (cause instanceof IOException) throw (IOException) cause;
      if (cause instanceof RuntimeException) throw (RuntimeException) cause;
      throw new RuntimeException(cause);
    } catch (ReflectiveOperationException e) {
      throw new RuntimeException(e);
    }
  }

  public static void main(String[] args) throws Exception {
    int port = Integer.parseInt(args[0]);
    String mode = args.length > 1 ? args[1] : "fault";
    String base = "http://127.0.0.1:" + port + "/upload";

    OkHttpClient client = createClient(250);
    RequestBody body = RequestBody.create(MediaType.parse("text/plain"), "Body");

    Request seedReq = new Request.Builder().url(base).post(body)
        .header("X-Logical", "L0").build();
    String seedBody = "";
    String seedEx = "none";
    Recorder.beginCall("L0");
    try {
      Response r = executeCall(client, seedReq);
      seedBody = r.body().string();
      r.body().close();
    } catch (IOException e) {
      seedEx = e.getClass().getName();
    } finally {
      Recorder.endCall();
    }
    Recorder.marker("SEED_DONE", seedBody);

    Request testReq = new Request.Builder().url(base).post(body)
        .header("X-Logical", "L1").build();
    boolean threwInterrupted = false;
    String exClass = "none";
    int code = -1;
    String respBody = "";

    Recorder.beginCall("L1");
    try {
      Response r = executeCall(client, testReq);
      code = r.code();
      respBody = r.body().string();
      r.body().close();
    } catch (InterruptedIOException e) {
      threwInterrupted = true;
      exClass = e.getClass().getName();
    } catch (IOException e) {
      exClass = e.getClass().getName();
    } finally {
      Recorder.endCall();
    }

    String detail = "seed=" + seedBody + "|seed_ex=" + seedEx + "|code=" + code
        + "|body=" + respBody + "|ex=" + exClass;

    if ("normal".equals(mode)) {
      if (!"seed connection pool".equals(seedBody)) {
        emit("FAIL", "seed_connection_not_established", detail);
      } else if (code == 200 && "ok".equals(respBody)) {
        emit("PASS", "normal_condition_returns_200", detail);
      } else {
        emit("FAIL", "normal_condition_unexpected", detail);
      }
      return;
    }

    if (!"seed connection pool".equals(seedBody)) {
      emit("FAIL", "seed_connection_not_established", detail);
    } else if (threwInterrupted) {
      emit("PASS", "read_timeout_surfaced_no_resend", detail);
    } else {
      emit("FAIL", "request_resent_after_read_timeout", detail);
    }
  }

  private static void emit(String outcome, String reason, String detail) {
    Recorder.marker("CLIENT_OUTCOME", outcome + ":" + reason);
    System.out.println("===RESULT===");
    System.out.println("outcome=" + outcome);
    System.out.println("reason=" + reason);
    System.out.println("detail=" + detail);
    System.out.flush();
  }
}
