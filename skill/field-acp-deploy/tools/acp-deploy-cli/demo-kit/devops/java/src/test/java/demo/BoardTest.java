package demo;
import org.junit.Test;
import static org.junit.Assert.assertEquals;

public class BoardTest {
    @Test public void acceptsOnlyACommitHash() {
        String sha = "abcd1234".repeat(5);
        assertEquals(sha, Board.revision(sha));
        assertEquals("local", Board.revision("main"));
        assertEquals("local", Board.revision(null));
    }
}
