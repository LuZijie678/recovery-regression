package cn.wu.cases.v3;

import okhttp3.MediaType;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.RequestBody;
import okhttp3.Response;

import cn.wu.agent.Recorder;

import java.io.IOException;
import java.util.concurrent.TimeUnit;

/** C3 的 3.x 版本：408 是否触发非幂等 POST 重发。 */
public final class C3Status408Retry {

  public static void main(String[] args) throws Exception {
    int port = Integer.parseInt(args[0]);
    String mode = args.length > 1 ? args[1] : "fault";
    String base = "http://127.0.0.1:" + port + "/pay";

    OkHttpClient client = new OkHttpClient.Builder()
        .readTimeout(3000, TimeUnit.MILLISECONDS)
        .connectTimeout(2000, TimeUnit.MILLISECONDS)
        .build();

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
