import { boardingStatus } from 'boarding';

@Entry
@Component
struct Index {
  build() {
    Column() {
      Text('TRIDOCK    /    TD 218').height(75).fontSize(15).fontColor(Color.White)
      Text('HGH    →    HKG').height(75).fontSize(35).fontWeight(FontWeight.Bold).fontColor(Color.White)
      Text('GATE   A12       SEAT   8F').height(75).fontSize(16).fontColor(Color.White)
      Text(boardingStatus(80, 100, false)).height(75).width('100%').textAlign(TextAlign.Center)
        .fontSize(23).fontWeight(FontWeight.Bold).fontColor(Color.Black).backgroundColor('#FFC73B')
    }.width('100%').height('100%').padding(24).justifyContent(FlexAlign.Center).backgroundColor('#0E1C38')
  }
}
