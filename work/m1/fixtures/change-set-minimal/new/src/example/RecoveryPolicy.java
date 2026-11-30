package example;

final class RecoveryPolicy {
    int adjust(int value) {
        if (value < 0) return 0;
        int offset = 2;
        return value + offset;
    }

    int adjust(String value) {
        return value.length();
    }

    int limit(boolean strict, int value) {
        if (!strict) return value;
        return Math.max(value, 0);
    }
}
