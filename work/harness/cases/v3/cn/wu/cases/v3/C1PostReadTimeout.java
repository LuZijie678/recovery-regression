package cn.wu.cases.v3;

import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;

import cn.wu.agent.Recorder;

import java.io.IOException;
import java.io.InterruptedIOException;
import java.util.concurrent.TimeUnit;

/** C1 的 3.x 版本（okhttp3 API），断言与 v2 完全一致。 */
public final class C1PostReadTimeout {

  public static void main(String[] args) throws Exception {
    int port = Integer.parseInt(args[0]);
    String mode = args.length > 1 ? args[1] : "fault";
    String base = "http://127.0.0.1:" + port + "/upload";

    OkHttpClient client = new OkHttpClient.Builder()
        .readTimeout(250, TimeUnit.MILLISECONDS)
        .build();

    RequestBody body = RequestBody.create(MediaType.parse("text/plain"), "Body");

    Request seedReq = new Request.Builder().url(base).post(body)
        .header("X-Logical", "L0").build();
    String seedBody = "";
    String seedEx = "none";
    Recorder.beginCall("L0");
    try {
      Response r = client.newCall(seedReq).execute();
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
      Response r = client.newCall(testReq).execute();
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
