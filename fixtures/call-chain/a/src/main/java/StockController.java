package demo.stock;

@RestController @Staff
class StockController {
    @Autowired StockService stock;

    @GetMapping("/stock")
    void inventory() {
        stock.load();
    }

    @PostMapping("/forecast")
    void forecast() {
        this.stock.load();
        stock.notifyClients();
    }
}
