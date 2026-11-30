package cn.wu.cases.v2;

import com.squareup.okhttp.MediaType;
import com.squareup.okhttp.OkHttpClient;
import com.squareup.okhttp.Request;
import com.squareup.okhttp.RequestBody;
import com.squareup.okhttp.Response;

import cn.wu.agent.Recorder;

import java.io.IOException;
import java.util.concurrent.TimeUnit;

/**
 * 案例 C3：服务端返回 408 时，非幂等 POST 是否被自动重发。
 *
 * 规范行为：408 是协议层状态码，调用方需要看到它；把 POST 静默重发会让服务端处理两次。
 * 断言取自 2.x 与 3.x 的既有行为契约（调用方看到服务端给的状态码），不是事后新写的测试。
 */
public final class C3Status408Retry {

  public static void main(String[] args) throws Exception {
    int port = Integer.parseInt(args[0]);
    String mode = args.length > 1 ? args[1] : "fault";
    String base = "http://127.0.0.1:" + port + "/pay";

    OkHttpClient client = new OkHttpClient();
    client.setReadTimeout(3000, TimeUnit.MILLISECONDS);
    client.setConnectTimeout(2000, TimeUnit.MILLISECONDS);

    RequestBody body = RequestBody.create(MediaType.parse("text/plain"), "amount=100");
    Request req = new Request.Builder().url(base).post(body)
        .header("X-Logical", "L1").build();

    int code = -1;
    String respBody = "";
    String exClass = "none";

    Recorder.beginCall("L1");
    try {
      Response r = client.newCall(req).execute();
      code = r.code();
      respBody = r.body().string();
      r.body().close();
    } catch (IOException e) {
      exClass = e.getClass().getName();
    } finally {
      Recorder.endCall();
    }

    String detail = "mode=" + mode + "|code=" + code + "|body=" + respBody + "|ex=" + exClass;
    if ("normal".equals(mode)) {
      if (code == 200 && "ok".equals(respBody)) {
        emit("PASS", "normal_condition_returns_200", detail);
      } else {
        emit("FAIL", "normal_condition_unexpected", detail);
      }
      return;
    }
    if (code == 408) {
      emit("PASS", "408_returned_to_caller", detail);
    } else if ("none".equals(exClass) && code == 200) {
      emit("FAIL", "post_resent_after_408", detail);
    } else {
      emit("FAIL", "unexpected_outcome", detail);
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
