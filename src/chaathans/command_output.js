// Plain text in, PNG out. Use AppKit only for drawing into an in-memory bitmap.
ObjC.import("AppKit");

function run() {
  const data = $.NSFileHandle.fileHandleWithStandardInput.readDataToEndOfFile;
  const input = JSON.parse(ObjC.unwrap($.NSString.alloc.initWithDataEncoding(data, $.NSUTF8StringEncoding)));
  const ink = $.NSColor.colorWithSRGBRedGreenBlueAlpha(0.09, 0.17, 0.19, 1);
  const style = $.NSMutableParagraphStyle.alloc.init;
  style.lineBreakMode = $.NSLineBreakByCharWrapping;
  style.lineSpacing = 3;
  function attributes(font) {
    const attrs = $.NSMutableDictionary.alloc.init;
    attrs.setObjectForKey(font, $.NSFontAttributeName);
    attrs.setObjectForKey(ink, $.NSForegroundColorAttributeName);
    attrs.setObjectForKey(style, $.NSParagraphStyleAttributeName);
    return attrs;
  }

  const width = 1100, margin = 38, inset = 18, top = 116;
  const textWidth = width - 2 * (margin + inset);
  const text = $(input.output);
  const mono = attributes($.NSFont.monospacedSystemFontOfSizeWeight(14, 0));
  const bounds = text.boundingRectWithSizeOptionsAttributesContext(
    $.NSMakeSize(textWidth, 2400), $.NSStringDrawingUsesLineFragmentOrigin, mono, $());
  const textHeight = Math.max(20, Math.ceil(bounds.size.height));
  const height = top + textHeight + 2 * inset + margin;
  const bitmap = $.NSBitmapImageRep.alloc.initWithBitmapDataPlanesPixelsWidePixelsHighBitsPerSampleSamplesPerPixelHasAlphaIsPlanarColorSpaceNameBytesPerRowBitsPerPixel(
    $(), width, height, 8, 4, true, false, $.NSDeviceRGBColorSpace, 0, 0);
  $.NSGraphicsContext.setCurrentContext($.NSGraphicsContext.graphicsContextWithBitmapImageRep(bitmap));

  $.NSColor.whiteColor.setFill;
  $.NSRectFill($.NSMakeRect(0, 0, width, height));
  $.NSColor.colorWithSRGBRedGreenBlueAlpha(0.96, 0.97, 0.97, 1).setFill;
  $.NSRectFill($.NSMakeRect(margin, margin, width - 2 * margin, height - top - margin));
  $.NSColor.colorWithSRGBRedGreenBlueAlpha(0.27, 0.51, 0.45, 1).setFill;
  $.NSRectFill($.NSMakeRect(margin, margin, 3, height - top - margin));
  $("Command output").drawAtPointWithAttributes($.NSMakePoint(margin, height - 63), attributes($.NSFont.boldSystemFontOfSize(22)));
  $(input.status).drawAtPointWithAttributes($.NSMakePoint(margin, height - 97), attributes($.NSFont.systemFontOfSize(16)));
  text.drawInRectWithAttributes($.NSMakeRect(margin + inset, margin + inset, textWidth, textHeight), mono);
  const png = bitmap.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({}));
  $.NSFileHandle.fileHandleWithStandardOutput.writeData(png);
}
