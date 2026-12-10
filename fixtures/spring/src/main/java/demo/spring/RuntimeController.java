package demo.spring;

import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@RestController
class RuntimeController {
    @GetMapping("${demo.runtime-path}")
    @ForStaff
    void runtimeStatus() {}
}
