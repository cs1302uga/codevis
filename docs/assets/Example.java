public class Example {
    record Person(String name, int age) {}

    public static void main(String[] args) {
        Person alice = new Person("Alice", 20);
        Person lead = alice;
        String greeting = alice.name();
        int[] scores = {95, 88, 100};
        System.out.println(greeting + ": " + scores.length);
    }
}
