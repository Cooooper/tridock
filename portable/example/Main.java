import dev.tridock.fare.Fare;
public class Main {
    public static void main(String[] args) {
        System.out.println(Fare.due(Integer.parseInt(args[0]), Integer.parseInt(args[1])));
    }
}
