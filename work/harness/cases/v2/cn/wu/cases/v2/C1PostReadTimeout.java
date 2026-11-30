package cn.wu.cases.v2;

import com.squareup.okhttp.MediaType;
import com.squareup.okhttp.OkHttpClient;
import com.squareup.okhttp.Request;
import com.squareup.okhttp.RequestBody;
import com.squareup.okhttp.Response;

import cn.wu.agent.Recorder;

import java.io.IOException;
import java.io.InterruptedIOException;
import java.util.concurrent.TimeUnit;

/**
 * 案例 C1（OkHttp #2394）：POST 已发出并等待响应时读取超时，是否被自动重发。
 *
 * 规范行为：请求已有可能被服务端处理，读取超时后不得自动重发，应向调用方抛 InterruptedIOException。
 * 该断言取自报告者 gist，不是事后修复测试的断言。
 */
public final class C1PostReadTimeout {

  public static void main(String[] args) throws Exception {
    int port = Integer.parseInt(args[0]);
    String mode = args.length > 1 ? args[1] : "fault";
    String base = "http://127.0.0.1:" + port + "/upload";

    OkHttpClient client = new OkHttpClient();
    client.setReadTimeout(250, TimeUnit.MILLISECONDS);

    RequestBody body = RequestBody.create(MediaType.parse("text/plain"), "Body");

    // 第 0 次请求：填充连接池，使被测请求走复用连接（streamCount == 2）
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

    // 被测请求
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
