package cn.wu.hc5;

import java.io.IOException;
import java.util.LinkedHashMap;
import java.util.Map;
import org.apache.hc.client5.http.classic.methods.HttpGet;
import org.apache.hc.client5.http.impl.classic.CloseableHttpClient;
import org.apache.hc.client5.http.impl.classic.CloseableHttpResponse;
import org.apache.hc.client5.http.impl.classic.HttpClients;
import org.apache.hc.core5.http.HttpHost;

/** The loopback proxy always refuses CONNECT. No authentication credentials are supplied. */
public final class TunnelCase {
    public static void main(String[] args) throws Exception {
        Map<String, Object> result = new LinkedHashMap<>();
        try (CloseableHttpClient client = HttpClients.custom()
                .setProxy(new HttpHost("http", "127.0.0.1", Integer.parseInt(args[0])))
                .disableAutomaticRetries().disableRedirectHandling().build()) {
            try (CloseableHttpResponse response = client.execute(new HttpGet("https://target.example:443/"))) {
                result.put("outcome", "returned");
                result.put("reason", Integer.toString(response.getCode()));
            } catch (IOException ex) {
                result.put("outcome", "threw");
                result.put("reason", ex.getClass().getName());
                result.put("detail", ex.getMessage());
            }
            TunnelLog.emit("client", result);
        }
        TunnelLog.mark("finished");
    }
}
