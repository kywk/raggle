package demo.stock;

class StockService {
    @Autowired PartsClient parts;
    @Autowired Events events;

    void load() {
        lookup();
    }

    private void lookup() {
        parts.fetch(context("one", "two"), "/parts/{id}");
        // parts.fetch(null, "/ignored");
    }

    void notifyClients() {
        parts.fetch(null, "/parts/" + currentId());
        LegacyClient.send();
        events.publish();
        UnknownClient.fetch("/unmapped");
    }

    void unused() { parts.fetch(null, "/unused"); }
}
