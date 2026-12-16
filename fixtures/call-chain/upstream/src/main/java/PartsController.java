package demo.parts;

@RestController @Staff
class PartsController {
    @GetMapping("/parts/{id}")
    void part(@PathVariable String id) {}
}
