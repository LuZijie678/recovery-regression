package example;

final class RecoveryPolicy {
    int adjust(int value) {
        int offset = 1;
        return value + offset;
    }

    int adjust(String value) {
        if (value.isEmpty()) return 0;
        return value.length();
    }

    int limit(boolean strict, int value) {
        return strict ? Math.max(value, 0) : value;
    }
}
