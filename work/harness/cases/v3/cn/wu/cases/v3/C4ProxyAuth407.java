package cn.wu.cases.v3;

import okhttp3.Authenticator;
import okhttp3.Credentials;
import okhttp3.OkHttpClient;
import okhttp3.Request;
import okhttp3.Response;
import okhttp3.Route;

import cn.wu.agent.Recorder;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.Proxy;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

/** C4 的 3.x 版本：HTTP 代理收到 407 挑战时调用 proxyAuthenticator 并携带凭证重试。 */
public final class C4ProxyAuth407 {

  public static void main(String[] args) throws Exception {
    int port = Integer.parseInt(args[0]);
    String mode = args.length > 1 ? args[1] : "fault";

    final AtomicInteger proxyAuthCalls = new AtomicInteger();
    final AtomicInteger originAuthCalls = new AtomicInteger();

    OkHttpClient client = new OkHttpClient.Builder()
        .connectTimeout(2000, TimeUnit.MILLISECONDS)
        .readTimeout(3000, TimeUnit.MILLISECONDS)
        .proxy(new Proxy(Proxy.Type.HTTP, new InetSocketAddress("127.0.0.1", port)))
        .authenticator(new Authenticator() {
          @Override
          public Request authenticate(Route route, Response response) throws IOException {
            originAuthCalls.incrementAndGet();
            Recorder.marker("AUTH_CALLED", "origin");
            return null;
          }
        })
        .proxyAuthenticator(new Authenticator() {
          @Override
          public Request authenticate(Route route, Response response) throws IOException {
            int n = proxyAuthCalls.incrementAndGet();
            Recorder.marker("AUTH_CALLED", "proxy");
            if (n > 1 || response.request().header("Proxy-Authorization") != null) {
              return null;
            }
            String cred = Credentials.basic("user", "pass");
            return response.request().newBuilder()
                .header("Proxy-Authorization", cred)
                .build();
          }
        })
        .build();

    Request req = new Request.Builder()
        .url("http://target.example/resource")
        .get()
        .header("X-Logical", "L1")
        .build();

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

    String detail = "mode=" + mode + "|code=" + code + "|body=" + respBody
        + "|proxyAuth=" + proxyAuthCalls.get() + "|originAuth=" + originAuthCalls.get()
        + "|ex=" + exClass;

    if ("normal".equals(mode)) {
      if (code == 200) {
        emit("PASS", "normal_proxy_returns_200", detail);
      } else {
        emit("FAIL", "normal_proxy_unexpected", detail);
      }
      return;
    }

    if (proxyAuthCalls.get() >= 1 && originAuthCalls.get() == 0 && code == 200) {
      emit("PASS", "proxy_authenticator_invoked_on_407", detail);
    } else if (originAuthCalls.get() >= 1) {
      emit("FAIL", "origin_authenticator_called_instead_of_proxy", detail);
    } else {
      emit("FAIL", "proxy_auth_not_completed", detail);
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
