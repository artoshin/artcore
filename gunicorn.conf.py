# Read by gunicorn from its working directory (/opt/artcoin in deploy/*.service), with the command-line flags of the unit.
#
# gunicorn 27's control socket defaults to $HOME/.gunicorn/gunicorn.ctl; the "artcoin" service user has no home, so every
# start logged "Control server error: [Errno 13] Permission denied: '/home/artcoin'". The node does not use it.
control_socket_disable = True
