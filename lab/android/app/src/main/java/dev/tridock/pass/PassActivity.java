package dev.tridock.pass;

import android.app.Activity;
import android.os.Bundle;
import android.view.Gravity;
import android.widget.LinearLayout;
import android.widget.TextView;
import dev.tridock.boarding.Boarding;

public final class PassActivity extends Activity {
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(LinearLayout.VERTICAL);
        page.setBackgroundColor(0xff0e1c38);
        page.setGravity(Gravity.CENTER);
        String[] lines = {"TRIDOCK    /    TD 218", "HGH    →    HKG", "GATE   A12       SEAT   8F",
                Boarding.status(80, 100, false)};
        int[] sizes = {15, 35, 16, 23};
        float dp = getResources().getDisplayMetrics().density;
        int side = (int)(24*dp);
        page.setPadding(side, 0, side, 0);
        for (int i = 0; i < lines.length; i++) {
            TextView text = new TextView(this);
            text.setText(lines[i]);
            text.setTextSize(sizes[i]);
            text.setGravity(Gravity.CENTER);
            text.setTextColor(i == 3 ? 0xff000000 : 0xffffffff);
            if (i == 3) text.setBackgroundColor(0xffffc73b);
            page.addView(text, -1, (int)(75*dp));
        }
        setContentView(page);
    }
}
