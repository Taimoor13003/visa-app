# Leave a Remote Desktop session WITHOUT locking the desktop, so that Chrome keeps drawing its pages.
# Run as administrator instead of closing the Remote Desktop window.
$id = (Get-Process -Id $PID).SessionId
tscon $id /dest:console
