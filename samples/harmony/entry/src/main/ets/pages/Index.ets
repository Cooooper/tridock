import { due } from '@tridock/fare';

@Entry
@Component
struct Index {
  build() {
    Column() {
      Text('TriDock | Due ' + due(18000, 1500) + ' cents').fontSize(22)
    }.width('100%').height('100%').justifyContent(FlexAlign.Center)
  }
}
