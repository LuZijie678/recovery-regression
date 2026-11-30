package cn.wu.cases.v2;

import com.squareup.okhttp.Dns;
import com.squareup.okhttp.MediaType;
import com.squareup.okhttp.OkHttpClient;
import com.squareup.okhttp.Request;
import com.squareup.okhttp.Response;

import cn.wu.agent.Recorder;

import java.io.IOException;
import java.net.InetAddress;
import java.net.UnknownHostException;
import java.util.ArrayList;
import java.util.List;
import java.util.concurrent.TimeUnit;

/**
 * 案例 C2（OkHttp #1736）：首条路由连接超时后，是否换下一条路由。
 *
 * 规范行为：连接阶段超时说明请求尚未发出，应继续尝试候选地址；最终应拿到 200。
 * 这是“不构成回归”的对照案例：2.7.5 与 3.2.0 都应通过。
 */
public final class C2ConnectTimeoutAltRoute {

  public static void main(String[] args) throws Exception {
    int port = Integer.parseInt(args[0]);
    String mode = args.length > 1 ? args[1] : "fault";
    final boolean withDeadRoute = !"normal".equals(mode);

    OkHttpClient client = new OkHttpClient();
    client.setConnectTimeout(400, TimeUnit.MILLISECONDS);
    client.setReadTimeout(3000, TimeUnit.MILLISECONDS);
    client.setDns(new Dns() {
      @Override
      public List<InetAddress> lookup(String hostname) throws UnknownHostException {
        List<InetAddress> out = new ArrayList<>();
        if (withDeadRoute) {
          out.add(InetAddress.getByName("192.0.2.1")); // TEST-NET-1，会被丢弃，只会超时
        }
        out.add(InetAddress.getByName("127.0.0.1"));
        return out;
      }
    });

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
