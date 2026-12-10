package demo.spring;

import org.springframework.web.bind.annotation.*;

import java.util.List;
import java.util.Map;

@RestController
@WidgetAudience
@RequestMapping("/demo/widgets")
class WidgetController {
    // @RecordChange here is a comment, not a write marker.
    @GetMapping(path = "/{widgetId:[a-z]{2}[0-9]+}")
    @ForPolicyholders
    Map<String, Object> getWidget(@PathVariable String widgetId) {
        return Map.of("widgetId", widgetId, "active", true);
    }

    @PostMapping("/search")
    Map<String, Object> searchWidgets(@RequestBody Map<String, String> filters, @RequestParam int limit) {
        return Map.of("items", List.of(), "total", 0);
    }

    @ForStaff
    @RequestMapping(path = "/refresh", method = RequestMethod.GET)
    @RecordChange
    void refreshWidgets() {}
}

@interface WidgetAudience {}
@interface ForPolicyholders {}
@interface ForStaff {}
@interface RecordChange {}
