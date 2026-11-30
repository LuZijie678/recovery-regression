package example;

final class Retry {
    static int policy(int n) {
        return n + 1;
    }

    static int execute(boolean retry, int n) {
        if (retry) {
            int adjusted = policy(n);
            try {
                return send(adjusted);
            } catch (IllegalArgumentException error) {
                throw new IllegalStateException("failed", error);
            }
        }
        return fallback(n);
    }

    static int send(int n) {
        if (n < 0) throw new IllegalArgumentException();
        return n;
    }

    static int fallback(int n) {
        return n;
    }
}
