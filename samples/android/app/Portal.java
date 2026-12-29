package dev.tridock.portal;
import android.app.Activity;
import android.os.Bundle;
import android.widget.TextView;
import dev.tridock.fare.Fare;

public class Portal extends Activity {
    @Override public void onCreate(Bundle data) {
        super.onCreate(data);
        TextView view = new TextView(this);
        view.setText("TriDock | Due " + Fare.due(18000, 1500) + " cents");
        view.setGravity(android.view.Gravity.CENTER);
        view.setTextSize(22);
        setContentView(view);
    }
}
