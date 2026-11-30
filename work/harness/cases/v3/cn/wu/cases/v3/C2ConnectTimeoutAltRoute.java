package cn.wu.cases.v3;

import okhttp3.Dns;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;

import cn.wu.agent.Recorder;

import java.io.IOException;
import java.net.InetAddress;
import java.net.UnknownHostException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

/** C2 的 3.x 版本：自定义 Dns 给出“不可达 + 可用”两条地址。 */
public final class C2ConnectTimeoutAltRoute {

  public static void main(String[] args) throws Exception {
    int port = Integer.parseInt(args[0]);
    String mode = args.length > 1 ? args[1] : "fault";
    final boolean withDeadRoute = !"normal".equals(mode);

    OkHttpClient client = new OkHttpClient.Builder()
        .connectTimeout(400, TimeUnit.MILLISECONDS)
        .readTimeout(3000, TimeUnit.MILLISECONDS)
        .dns(new Dns() {
          @Override
          public List<InetAddress> lookup(String hostname) throws UnknownHostException {
            List<InetAddress> out = new ArrayList<>();
            if (withDeadRoute) {
              out.add(InetAddress.getByName("192.0.2.1"));
            }
            out.add(InetAddress.getByName("127.0.0.1"));
            return out;
          }
        })
        .build();

    Request req = new Request.Builder().url("http://route.test:" + port + "/ping").get()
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
    if (code == 200 && "pong".equals(respBody)) {
      emit("PASS", "alternate_route_used_and_succeeded", detail);
    } else if ("none".equals(exClass)) {
      emit("FAIL", "unexpected_response", detail);
    } else {
      emit("FAIL", "no_failover_on_connect_timeout", detail);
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
