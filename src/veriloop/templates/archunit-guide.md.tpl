# ArchUnit Integration Guide (JVM Projects)

`ArchUnit` executes inside your JVM test runner (JUnit 5 / Maven / Gradle) rather than as a standalone Python CLI.
Pair Veriloop's static `java_kotlin` scanner with ArchUnit via `veriloop check --test-cmd "./gradlew test"`:

```java
import com.tngtech.archunit.junit.AnalyzeClasses;
import com.tngtech.archunit.junit.ArchTest;
import com.tngtech.archunit.lang.ArchRule;
import static com.tngtech.archunit.lang.syntax.ArchRuleDefinition.noClasses;

@AnalyzeClasses(packages = "com.example")
public class ArchitectureBoundariesTest {
    @ArchTest
    static final ArchRule domain_must_not_depend_on_infrastructure =
        noClasses().that().resideInAPackage("..domain..")
            .should().dependOnClassesThat().resideInAPackage("..infrastructure..");
}
```
