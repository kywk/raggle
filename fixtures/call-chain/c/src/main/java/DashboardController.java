package demo.dashboard;

@RestController @Staff
class DashboardController {
    @Autowired StockClient client;

    @GetMapping("/dashboard")
    void dashboard() {
        client.read("/stock");
        client.submit("/forecast");
    }
}
