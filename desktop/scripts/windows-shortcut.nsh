!include "Win\COM.nsh"
!include "Win\Propkey.nsh"

; Associate the already-created shortcut with the same taskbar identity as the app.
Function SetShortcutIdentity
  System::Call 'shell32::SHGetPropertyStoreFromParsingName(w "$SMPROGRAMS\Chaathans.lnk", p 0, i 2, g "${IID_IPropertyStore}", *p .r0) i.r1'
  ${If} $1 = 0
    System::Call '*${SYSSTRUCT_PROPERTYKEY}(${PKEY_AppUserModel_ID}) p.r2'
    System::Call 'shlwapi::SHStrDupW(w "dev.chaathans.desktop", *p .r4) i.r1'
    ${If} $1 = 0
      System::Call '*${SYSSTRUCT_PROPVARIANT}(${VT_LPWSTR},,p r4) p.r3'
      ${IPropertyStore::SetValue} $0 '($2,$3).r1'
      ${If} $1 = 0
        ${IPropertyStore::Commit} $0 '().r1'
      ${EndIf}
      System::Call 'ole32::PropVariantClear(p r3)'
      System::Free $3
    ${EndIf}
    System::Free $2
    ${IUnknown::Release} $0 ""
  ${EndIf}
  ${If} $1 != 0
    DetailPrint "Windows could not associate the Start menu shortcut with Chaathans ($1)."
  ${EndIf}
FunctionEnd
