Set objShell = CreateObject("WScript.Shell")
' Открываем зимнюю версию игры в браузере по умолчанию
objShell.Run """" & objShell.ExpandEnvironmentStrings("%USERPROFILE%") & "\Desktop\Game\Winter Update\hammer-arcade.html""", 1, False
' Ждем 2 секунды, чтобы браузер успел запуститься
WScript.Sleep 2000
' Отправляем нажатие F11 для перехода в полноэкранный режим
objShell.SendKeys "{F11}"
