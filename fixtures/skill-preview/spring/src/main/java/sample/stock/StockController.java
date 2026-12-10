package sample.stock;

import java.util.Map;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/sample/stock")
class StockController {
    @GetMapping("/{sku}")
    @StockStaff
    Map<String, Object> read(@PathVariable String sku) {
        return Map.of("sku", sku, "available", 3);
    }

    @PostMapping("/recount")
    void recount() {}
}

/** Marks operations documented for internal stock staff. */
@interface StockStaff {}
